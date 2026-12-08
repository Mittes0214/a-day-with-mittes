"""两种照片的额度：露脸每个聊天每天三张、每人每天一张（各聊天合计），日常分享不限；
额度只按今天已发出的照片算（每个聊天、每个人分别计），店长、本地预览和每日分享不受限。"""

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import importlib
import json
import sqlite3

import pytest


module = importlib.import_module("plugins.01_a_day_with_mittes.camera.store")
service_module = importlib.import_module("plugins.01_a_day_with_mittes.camera.service")


def request(index, *, stream="group", user="guest", persona="", preview=False):
    return {"stream_id": stream, "source_msg_id": f"message-{index}", "requester": {"platform": "qq", "user_id": user},
            "requester_persona": persona, "preview": preview, "snapshot": {}}


@pytest.fixture
def store(tmp_path):
    result = module.CameraStore(tmp_path / "camera")
    result.initialize()
    return result


def sent(store, index, kind, card, **kwargs):
    """落一张已发出的照片：取景方案里的种类和构图卡就是计数依据。"""
    record = store.create(request(index, **kwargs))
    record["plan"] = {"photo_kind": kind, "card": card}
    record["status"] = "sent"
    store.save(record)
    return record


def service_for(store):
    service = service_module.PhotoService(SimpleNamespace(), Path("."), store.root.parent, AsyncMock())
    service.store = store
    return service


def test_only_sent_photos_of_this_chat_today_count(store):
    sent(store, 1, "face", "s_arm")
    sent(store, 2, "face", "s_timer")
    sent(store, 3, "casual", "c_hold")
    sent(store, 4, "face", "s_arm", stream="other")
    sent(store, 5, "face", "s_arm", persona="Sweyn")  # 店长豁免，不计
    queued = store.create(request(6))
    queued["plan"] = {"photo_kind": "face", "card": "s_arm"}
    store.save(queued)  # 还没发出，不计
    assert store.kinds_sent_today("group") == {"face": 2, "casual": 1}


def test_natural_day_resets_at_tokyo_midnight(store, monkeypatch):
    moment = datetime.fromisoformat("2026-10-17T14:59:59+00:00")  # 东京 23:59:59
    monkeypatch.setattr(module, "datetime", SimpleNamespace(now=lambda tz: moment.astimezone(tz)))
    sent(store, 1, "face", "s_arm")
    assert store.kinds_sent_today("group") == {"face": 1}
    moment = datetime.fromisoformat("2026-10-17T15:00:00+00:00")  # 东京第二天零点
    assert store.kinds_sent_today("group") == {}


def test_face_is_three_per_chat_per_day_then_downgrades(store):
    service = service_for(store)
    assert set(service._photo_options(store.create(request(1)))) == {"casual", "face"}
    for index in range(2, 5):
        user = f"guest-{index}"
        assert "face" in service._photo_options(store.create(request(100 + index, user=user)))
        sent(store, index, "face", "s_arm", user=user)
    assert set(service._photo_options(store.create(request(10, user="newcomer")))) == {"casual"}
    # 其他聊天不受影响
    assert "face" in service._photo_options(store.create(request(11, stream="other", user="newcomer")))


def test_face_is_one_per_person_per_day_across_chats(store):
    service = service_for(store)
    sent(store, 1, "face", "s_arm", user="koko")
    # 同一个人在这个聊天和别的聊天都用完了，别人不受影响
    assert set(service._photo_options(store.create(request(2, user="koko")))) == {"casual"}
    assert set(service._photo_options(store.create(request(3, stream="other", user="koko")))) == {"casual"}
    assert "face" in service._photo_options(store.create(request(4, user="niya")))
    # 同一个号码换平台算另一个人；日常分享不占这一张
    other = store.create({**request(5, user="koko"), "requester": {"platform": "telegram", "user_id": "koko"}})
    assert "face" in service._photo_options(other)
    sent(store, 6, "casual", "c_hold", user="niya")
    assert "face" in service._photo_options(store.create(request(7, user="niya")))
    assert store.kinds_sent_today_to({"platform": "qq", "user_id": "koko"}) == {"face": 1}
    assert store.kinds_sent_today_to(None) == {}


@pytest.mark.parametrize("kwargs", [{"persona": "Sweyn"}, {"preview": True}])
def test_owner_and_preview_get_every_kind(store, kwargs):
    service = service_for(store)
    for index in range(3):
        sent(store, index, "face", "s_arm")
    record = store.create(request(9, **kwargs))
    assert record["quota"]["exempt"] is True
    assert set(service._photo_options(record)) == {"casual", "face"}


def test_cards_avoid_the_ones_just_used_in_this_chat(store):
    service = service_for(store)
    sent(store, 1, "casual", "c_lap")
    sent(store, 2, "casual", "c_hold")
    sent(store, 3, "face", "s_timer", user="someone-else")
    for index in range(20):
        options = service._photo_options(store.create(request(100 + index)))
        assert sorted(options["casual"]) == sorted([*service_module.CASUAL_CARDS, "c_feet"])
        # 最近两张日常分享卡排到最后（新的在前），此刻只适合它们时仍可选；脚下卡只给点名看鞋袜的，总在最末
        assert options["casual"][-3:] == ["c_hold", "c_lap", "c_feet"]
        assert options["face"][-1] == "s_timer"


def test_downgrade_is_explained_to_the_planner():
    record = {"requester_name": "阿铭", "source_msg_id": "9", "source_text": "看看你", "instruction": "看看你",
              "plan": {"photo_kind": "casual", "asked_for": "face"}}
    note = service_module.delivery_note(record)
    assert note.startswith("↑ 这张是给阿铭拍的。对方原本想要露脸照，这次她自己选了拍日常分享")
    assert "不提额度、次数或概率" in note and note.endswith("回应「看看你」(msg_id=9)")
    record["plan"] = {"photo_kind": "face", "asked_for": "face"}
    assert service_module.delivery_note(record) == "↑ 这张是给阿铭拍的，回应「看看你」(msg_id=9)"


def test_reset_frees_today_and_survives_stale_saves(store):
    old = sent(store, 1, "face", "s_arm")
    store.reset_quota()
    assert store.kinds_sent_today("group") == {}
    old["events"].append({"stage": "note"})
    store.save(old)  # 工作中的旧副本不能把重置标记覆盖掉
    assert store.get(old["id"])["quota"]["reset"] is True
    assert store.kinds_sent_today("group") == {}
    sent(store, 2, "face", "s_arm")
    assert store.kinds_sent_today("group") == {"face": 1}


def test_duplicate_returns_the_existing_task(store):
    first = store.create(request(0))
    assert store.create(request(0)) == first
    with sqlite3.connect(store.db) as con:
        assert con.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1


def test_unverified_identity_cannot_create_a_real_task(store):
    with pytest.raises(ValueError, match="真实消息验证"):
        store.create({**request(0), "requester": {"platform": "", "user_id": ""}})
    assert store.create({**request(1, preview=True), "requester": None})["quota"]["exempt"] is True


def test_recovery_marks_unfinished_tasks_without_retrying(store):
    queued = store.create(request(0))
    planning = store.create(request(1))
    planning["status"] = "planning"
    store.save(planning)
    sending = store.create(request(2))
    sending["status"] = "sending"
    store.save(sending)
    module.CameraStore(store.root).recover()
    assert store.get(queued["id"])["status"] == "queued"
    assert store.get(planning["id"])["status"] == "interrupted"
    assert store.get(sending["id"])["status"] == "delivery_unknown"
    assert json.loads(json.dumps(store.get(sending["id"])))["events"][-1]["stage"] == "delivery_unknown"


# ---- 每人每周总额度：滚动 7 天，两种照片、所有聊天合计最多三张；从 2026-11-30 零点（东京）起统计 ----

def backdate(store, record, delta):
    """把一条任务的受理时间往前挪，模拟几天前拍的照片。"""
    moment = (datetime.now(module.QUOTA_TIMEZONE) - delta).astimezone(module.timezone.utc).isoformat()
    with sqlite3.connect(store.db) as con:
        con.execute("UPDATE tasks SET created_at=? WHERE id=?", (moment, record["id"]))


def test_weekly_counts_every_kind_and_chat_and_pending_tasks(store):
    koko = {"platform": "qq", "user_id": "koko"}
    sent(store, 1, "casual", "c_hold", user="koko")
    sent(store, 2, "face", "s_arm", user="koko", stream="other")
    store.create(request(3, user="koko"))  # 已接下还没发出，也先占着
    sent(store, 4, "face", "s_arm", user="niya")  # 别人不算
    sent(store, 5, "face", "s_arm", user="koko", persona="Sweyn")  # 豁免不算
    failed = store.create(request(6, user="koko"))
    failed["status"] = "failed"
    store.save(failed)  # 失败不算
    assert len(store.weekly_taken(koko)) == 3
    assert store.weekly_taken(None) == []


def test_weekly_window_rolls_and_starts_at_11_30(store, monkeypatch):
    koko = {"platform": "qq", "user_id": "koko"}
    old = sent(store, 1, "casual", "c_hold", user="koko")
    backdate(store, old, module.timedelta(days=7, minutes=1))  # 刚滑出 7 天
    recent = sent(store, 2, "casual", "c_hold", user="koko")
    backdate(store, recent, module.timedelta(days=6, hours=23))
    assert len(store.weekly_taken(koko)) == 1
    # 统计起点之前的照片不算，即使还在 7 天内
    monkeypatch.setattr(module, "WEEKLY_START", datetime.now(module.QUOTA_TIMEZONE) - module.timedelta(days=3))
    assert store.weekly_taken(koko) == []


def test_weekly_limit_declines_until_the_oldest_falls_out(store):
    service = service_for(store)
    first = sent(store, 1, "casual", "c_hold", user="koko")
    backdate(store, first, module.timedelta(days=5))
    sent(store, 2, "face", "s_arm", user="koko")
    assert service._weekly_decline(request(9, user="koko")) is None  # 两张，还能拍
    sent(store, 3, "casual", "c_lap", user="koko", stream="other")
    decline = service._weekly_decline(request(9, user="koko"))
    assert decline["reason_code"] == "weekly_limit"
    reopen = datetime.now(module.QUOTA_TIMEZONE) + module.timedelta(days=2)
    assert f"{reopen.month} 月 {reopen.day} 日" in decline["reason"] and "3 张" in decline["reason"]
    assert "额度" in decline["planner_guidance"] and service_module.DECLINE_GUIDANCE in decline["planner_guidance"]
    assert service._weekly_decline(request(9, user="koko", persona="Sweyn")) is None
    assert service._weekly_decline(request(9, user="niya")) is None


def test_reset_also_frees_weekly(store):
    for index in range(3):
        sent(store, index, "casual", "c_hold", user="koko")
    store.reset_quota()
    assert store.weekly_taken({"platform": "qq", "user_id": "koko"}) == []


@pytest.mark.parametrize("kwargs", [{}, {"persona": "Sweyn"}, {"preview": True}])
def test_no_face_photo_at_school(store, kwargs):
    """在学校的时段（日程 kind=上学）谁要都只给日常分享，店长、豁免也一样；其他时段照常。"""
    service = service_for(store)
    at_school = store.create({**request(1, **kwargs), "snapshot": {"kind": "上学"}})
    assert set(service._photo_options(at_school)) == {"casual"}
    commuting = store.create({**request(2, **kwargs), "snapshot": {"kind": "通勤"}})
    assert set(service._photo_options(commuting)) == {"casual", "face"}


def test_director_asks_for_a_simple_expression():
    from importlib import import_module
    director = import_module("plugins.01_a_day_with_mittes.camera.prompts").DIRECTOR
    assert "look 只写一个好画的简单神情" in director and "由来和依据写进 basis" in director
