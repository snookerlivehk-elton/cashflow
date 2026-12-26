from cashflow.consensus import WEIGHTS, combine_rankings, consensus_from_boards, rank_points


def test_hardcoded_weights():
    assert WEIGHTS == {
        "interval": 30,
        "rank_points": 15,
        "shorten": 20,
        "gap": 20,
        "cumulative": 10,
        "sudden": 5,
    }
    assert sum(WEIGHTS.values()) == 100


def test_rank_points_only_top_six():
    assert rank_points(1) == 6
    assert rank_points(6) == 1
    assert rank_points(7) == 0
    assert rank_points(None) == 0


def test_weights_prefer_interval_and_rank_points():
    boards = {
        "interval": {"2": 1, "9": 2},
        "rank_points": {"2": 1, "8": 2},
        "shorten": {"9": 1},
        "gap": {"9": 1},
        "cumulative": {"9": 1},
        "sudden": {"9": 1},
    }
    rows = combine_rankings(boards)
    # 9: interval 5*30 + shorten 6*20 + gap 6*20 + cumulative 6*10 + sudden 6*5 = 480
    # 2: interval 6*30 + rank_points 6*15 = 270
    # 8: rank_points 5*15 = 75
    assert [row["horse"] for row in rows] == ["9", "2", "8"]
    assert rows[0]["score"] == 480
    assert rows[1]["score"] == 270
    assert rows[2]["score"] == 75


def test_zero_scores_and_ties_use_horse_number():
    payload = consensus_from_boards(
        interval_rows=[
            {"horse": "4", "rank": 1},
            {"horse": "1", "rank": 2},
        ],
        rank_point_rows=[
            {"horse": "4", "rank": 1, "points": 0},
            {"horse": "1", "rank": 2, "points": 8},
        ],
        shorten_rows=[
            {"horse": "1", "rank": None, "score": 0},
            {"horse": "4", "rank": 1, "score": 0.2},
        ],
        gap_rows=[],
        cumulative_rows=[],
        sudden_rows=[],
    )
    horses = [row["horse"] for row in payload["horses"]]
    # horse 1: interval 5*30 + rank_points 5*15 = 225
    # horse 4: interval 6*30 + shorten 6*20 = 300; rank-points ignored because points are 0
    assert horses == ["4", "1"]
    assert payload["horses"][0]["score"] == 300
    assert payload["horses"][1]["score"] == 225


def test_only_six_horses_are_returned():
    interval = [{"horse": str(n), "rank": n} for n in range(1, 9)]
    payload = consensus_from_boards(
        interval_rows=interval,
        rank_point_rows=[],
        shorten_rows=[],
        gap_rows=[],
        cumulative_rows=[],
        sudden_rows=[],
    )
    assert [row["horse"] for row in payload["horses"]] == ["1", "2", "3", "4", "5", "6"]
    assert payload["horses"][0]["ranks"]["interval"] == 1
    assert payload["horses"][0]["ranks"]["sudden"] is None
    assert payload["title"] == "綜合指數"
