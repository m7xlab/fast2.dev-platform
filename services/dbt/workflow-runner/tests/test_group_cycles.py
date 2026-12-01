"""Task groups built from dbt folders never depend on each other in a cycle."""
from fast2dev_dbt_runner.utils import acyclic_group_paths


def test_projects_without_cycles_keep_their_folders():
    paths = {"stg": ["proj", "staging"], "int": ["proj", "intermediate"], "mart": ["proj", "marts"]}
    edges = [("stg", "int"), ("int", "mart")]
    assert acyclic_group_paths(paths, edges) == paths


def test_folders_that_read_each_other_are_merged():
    paths = {
        "stg": ["analytics_team", "staging"],
        "int_a": ["analytics_team", "intermediate"],
        "int_b": ["analytics_team", "intermediate"],
        "mart_a": ["analytics_team", "marts"],
        "mart_b": ["analytics_team", "marts"],
    }
    edges = [("stg", "int_a"), ("int_a", "mart_a"), ("mart_a", "int_b"), ("int_b", "mart_b")]
    out = acyclic_group_paths(paths, edges)
    assert out["stg"] == ["analytics_team", "staging"]
    for node in ("int_a", "int_b", "mart_a", "mart_b"):
        assert out[node] == ["analytics_team", "intermediate-marts"]


def test_cycles_below_the_top_level_are_merged_where_they_occur():
    paths = {
        "a": ["p", "marts", "finance"],
        "b": ["p", "marts", "sales"],
        "c": ["p", "marts", "finance"],
        "d": ["p", "staging"],
    }
    edges = [("d", "a"), ("a", "b"), ("b", "c")]
    out = acyclic_group_paths(paths, edges)
    assert out["a"] == out["b"] == out["c"] == ["p", "marts", "finance-sales"]
    assert out["d"] == ["p", "staging"]


def test_a_model_next_to_a_group_it_loops_with_moves_into_the_group():
    paths = {"top": ["p"], "inner_a": ["p", "marts"], "inner_b": ["p", "marts"]}
    edges = [("inner_a", "top"), ("top", "inner_b")]
    out = acyclic_group_paths(paths, edges)
    assert out["top"] == ["p", "marts"]
    assert out["inner_a"] == out["inner_b"] == ["p", "marts"]


def test_merging_that_creates_a_new_cycle_one_level_down_is_resolved():
    paths = {
        "i_x": ["p", "intermediate", "x"],
        "i_y": ["p", "intermediate", "y"],
        "m_x": ["p", "marts", "x"],
        "m_y": ["p", "marts", "y"],
    }
    edges = [("i_x", "m_y"), ("m_y", "i_y"), ("i_y", "m_x"), ("m_x", "i_x")]
    out = acyclic_group_paths(paths, edges)
    groups = {tuple(p) for p in out.values()}
    assert groups == {("p", "intermediate-marts", "x-y")}


def test_edges_to_nodes_outside_the_group_are_ignored():
    paths = {"a": ["p", "marts"]}
    assert acyclic_group_paths(paths, [("seed.p.s", "a"), ("a", "a")]) == paths
