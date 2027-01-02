from cashflow.lifecycle import (
    Lifecycle,
    LifecycleInputs,
    cadence_seconds,
    classify_lifecycle,
    next_stagnant_frames,
    should_attribute,
)


def test_open_late_near_at_post_closed():
    assert (
        classify_lifecycle(LifecycleInputs(scene_num=7, scene_status=0)).value
        == "OPEN"
    )
    assert (
        classify_lifecycle(LifecycleInputs(scene_num=5, scene_status=1)).value
        == "LATE"
    )
    assert (
        classify_lifecycle(LifecycleInputs(scene_num=5, scene_status=2)).value
        == "NEAR"
    )
    assert (
        classify_lifecycle(LifecycleInputs(scene_num=5, scene_status=5)).value
        == "AT_POST"
    )
    assert (
        classify_lifecycle(LifecycleInputs(scene_num=5, scene_status=6)).value
        == "CLOSED"
    )


def test_type5_alone_is_not_sealed():
    life = classify_lifecycle(
        LifecycleInputs(
            scene_num=5,
            scene_status=5,
            stagnant_win_frames=0,
            ever_at_post=True,
        )
    )
    assert life == Lifecycle.AT_POST
    assert should_attribute(life)


def test_three_unchanged_frames_do_not_seal():
    life = classify_lifecycle(
        LifecycleInputs(
            scene_num=5,
            scene_status=5,
            stagnant_win_frames=3,
            ever_at_post=True,
            quiet_sec=6.0,
        )
    )
    assert life == Lifecycle.AT_POST


def test_sealed_requires_90_quiet_seconds_after_at_post():
    def life_at(quiet):
        return classify_lifecycle(
            LifecycleInputs(scene_num=5, scene_status=5, ever_at_post=True, quiet_sec=quiet)
        )

    assert life_at(89.9) == Lifecycle.AT_POST
    life = life_at(90.0)
    assert life == Lifecycle.SEALED
    assert not should_attribute(life)
    assert life_at(0.0) == Lifecycle.AT_POST


def test_time_bar_near_without_status_2():
    life = classify_lifecycle(
        LifecycleInputs(
            scene_num=5,
            scene_status=1,
            time_bar={"5": 1, "10": 1, "15": 1, "start": 1},
        )
    )
    assert life == Lifecycle.NEAR


def test_time_bar_start_alone_not_at_post():
    life = classify_lifecycle(
        LifecycleInputs(
            scene_num=6,
            scene_status=0,
            time_bar={"start": 1, "30": 0},
        )
    )
    assert life == Lifecycle.OPEN


def test_result_scene_closes():
    life = classify_lifecycle(
        LifecycleInputs(scene_num=4, scene_status=5, result_scene=4)
    )
    assert life == Lifecycle.CLOSED


def test_cadence_buckets():
    assert 2 <= cadence_seconds(Lifecycle.AT_POST) <= 5
    assert 5 <= cadence_seconds(Lifecycle.NEAR) <= 10
    assert 15 <= cadence_seconds(Lifecycle.OPEN) <= 30


def test_minutes_to_post_cadence_buckets():
    from cashflow.lifecycle import cadence_for_minutes_to_post

    assert cadence_for_minutes_to_post(150) == 300
    assert cadence_for_minutes_to_post(120.1) == 300
    assert cadence_for_minutes_to_post(120) == 120
    assert cadence_for_minutes_to_post(90) == 120
    assert cadence_for_minutes_to_post(30.1) == 120
    assert cadence_for_minutes_to_post(30) == 15
    assert cadence_for_minutes_to_post(20) == 15
    assert cadence_for_minutes_to_post(15.1) == 15
    assert cadence_for_minutes_to_post(15) == 10
    assert cadence_for_minutes_to_post(12) == 10
    assert cadence_for_minutes_to_post(10.1) == 10
    assert cadence_for_minutes_to_post(10) == 10
    assert cadence_for_minutes_to_post(7) == 10
    assert cadence_for_minutes_to_post(5.1) == 10
    assert cadence_for_minutes_to_post(5) == 5
    assert cadence_for_minutes_to_post(4) == 5
    assert cadence_for_minutes_to_post(3.1) == 5
    assert cadence_for_minutes_to_post(3) == 5
    assert cadence_for_minutes_to_post(1.01) == 5
    assert cadence_for_minutes_to_post(1) == 3.05
    assert cadence_for_minutes_to_post(0) == 3.05
    assert cadence_for_minutes_to_post(-2) == 3.05
    # sealed / closed override minutes (mid of 20–45)
    assert cadence_for_minutes_to_post(1, lifecycle=Lifecycle.SEALED) == 32.5
    assert cadence_for_minutes_to_post(1, lifecycle=Lifecycle.CLOSED) == 32.5


def test_estimate_minutes_from_time_bar():
    from cashflow.lifecycle import (
        cadence_for_minutes_to_post,
        estimate_minutes_from_time_bar,
    )

    assert estimate_minutes_from_time_bar({"30": 1, "15": 0}) == 30
    assert estimate_minutes_from_time_bar({"15": 1, "10": 1, "5": 1}) == 5
    assert estimate_minutes_from_time_bar({"30": 0, "15": 0}) is None
    # time_bar fallback when minutes unknown
    assert cadence_for_minutes_to_post(None, time_bar={"15": 1, "10": 0}) == 10
    assert cadence_for_minutes_to_post(None, time_bar={"30": 1}) == 15
    assert cadence_for_minutes_to_post(None, time_bar={"3": 1}) == 5


def test_ui_refresh_defaults():
    from cashflow.lifecycle import ui_refresh_seconds

    assert ui_refresh_seconds(Lifecycle.OPEN) == 20
    assert ui_refresh_seconds(Lifecycle.LATE) == 8
    assert ui_refresh_seconds(Lifecycle.NEAR) == 8
    assert ui_refresh_seconds(Lifecycle.AT_POST) == 3.05
    assert ui_refresh_seconds(Lifecycle.OPEN, minutes_to_post=2) == 5
    assert ui_refresh_seconds(Lifecycle.SEALED) == 0
    assert ui_refresh_seconds(Lifecycle.CLOSED) == 0
    assert ui_refresh_seconds(Lifecycle.OPEN, meeting_active=False) == 0
    assert ui_refresh_seconds(Lifecycle.OPEN, minutes_to_post=150) == 300
    assert ui_refresh_seconds(Lifecycle.OPEN, minutes_to_post=4) == 5


def test_stagnant_counter():
    assert next_stagnant_frames(100.0, 100.0, 0) == 1
    assert next_stagnant_frames(100.0, 100.0, 2) == 3
    assert next_stagnant_frames(100.0, 150.0, 2) == 0


def test_monitor_scene5_transitions(load_fixture):
    data = load_fixture("monitor-scene5-lifecycle.json")
    stagnant = 0
    prev_win = None
    ever_at_post = False
    seen = []
    from cashflow.models import parse_fetched_at

    changed_at = None
    for poll in data["polls"]:
        win = poll["pool_WIN"]
        ts = parse_fetched_at(poll["ts"])
        if prev_win is None or abs(win - prev_win) >= 1:
            changed_at = ts
        stagnant = next_stagnant_frames(prev_win, win, stagnant)
        status = poll["scene_status"]
        if status is not None and status >= 5:
            ever_at_post = True
        life = classify_lifecycle(
            LifecycleInputs(
                scene_num=5,
                scene_status=status,
                focus_scene=poll["focus_scene"],
                focus_type=poll["focus_type"],
                result_scene=poll["result_scene"],
                time_bar=poll["time_bar"],
                stagnant_win_frames=stagnant,
                ever_at_post=ever_at_post,
                quiet_sec=(ts - changed_at).total_seconds(),
            )
        )
        if not seen or seen[-1] != life.value:
            seen.append(life.value)
        prev_win = win

    # Expect progression through late/near/at_post then sealed then closed
    assert "LATE" in seen or "NEAR" in seen
    assert "AT_POST" in seen
    assert "SEALED" in seen
    assert "CLOSED" in seen
    # Critical: AT_POST appears before SEALED (type=5 alone not sealed)
    assert seen.index("AT_POST") < seen.index("SEALED")
