"""Money-list bars use one blue family. Scoring is unchanged."""

from cashflow.scoring_version import SCORING_VERSION
from cashflow.web import PAGE_HTML


def test_money_list_bars_use_approved_blue_family():
    assert SCORING_VERSION == 5
    assert ".pool-chart-legend { display: flex; flex-wrap: wrap; gap: 0.55rem; font-size: 0.72rem; color: var(--text);" in PAGE_HTML
    assert ".pool-key { color: var(--text); }" in PAGE_HTML
    assert ".pool-bar.pool-win, .pool-key.pool-win::before { background: #e7f4ff; }" in PAGE_HTML
    assert ".pool-bar.pool-pla, .pool-key.pool-pla::before { background: #b7dbff; }" in PAGE_HTML
    assert ".pool-bar.pool-qin, .pool-key.pool-qin::before { background: #7eb8f2; }" in PAGE_HTML
    assert ".pool-bar.pool-qpl, .pool-key.pool-qpl::before { background: #4a90d9; }" in PAGE_HTML
    assert ".pool-bar.pool-up, .pool-key.pool-up::before { background: #2b6cb0; }" in PAGE_HTML
    assert ".pool-bar.pool-down, .pool-key.pool-down::before { background: #1a4f86; }" in PAGE_HTML
    assert "\n  .pool-win, .pool-key.pool-win::before" not in PAGE_HTML
    assert "repeating-linear-gradient(135deg, #c46b4a" not in PAGE_HTML
    assert "background: #5b8def; }\n  .pool-pla" not in PAGE_HTML
    assert "background: #3cb371; }" not in PAGE_HTML
    assert "background: #d8c27a; }" not in PAGE_HTML
    assert "background: #e0a23a; }" not in PAGE_HTML
    assert "background: #8d6bb8; }" not in PAGE_HTML
    assert "Math.max(1, Math.round(part[2] / max * 84))" in PAGE_HTML
    assert "['獨贏', 'win'" in PAGE_HTML
    assert "['位置', 'pla'" in PAGE_HTML
    assert "['連贏', 'qin'" in PAGE_HTML
    assert "['位置Q', 'qpl'" in PAGE_HTML
    assert "['孖寶上', 'up'" in PAGE_HTML
    assert "['孖寶下', 'down'" in PAGE_HTML
