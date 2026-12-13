import pytest

from fast2dev_bi_tools.layout import LayoutError, build_position, check_position

DASHBOARD_4 = [
    {"header": "iVDrive fleet", "size": "large"},
    {"markdown": "Monthly charging and driving by country."},
    {"row": [{"chart": 1, "width": 3, "height": 20}, {"chart": 2, "width": 3, "height": 20},
             {"chart": 3, "width": 3, "height": 20}, {"chart": 4, "width": 3, "height": 20}]},
    {"tabs": [
        {"title": "Charging", "blocks": [{"chart": 5}]},
        {"title": "Driving", "blocks": [{"chart": 6}]},
        {"title": "Efficiency", "blocks": [{"row": [{"chart": 7, "width": 8},
                                                     {"column": [{"markdown": "Notes"}], "width": 4}]}]},
    ]},
]


def test_dashboard_4_shape():
    position, charts = build_position(DASHBOARD_4, "Fleet")
    assert charts == [1, 2, 3, 4, 5, 6, 7]
    assert position["HEADER_ID"]["meta"]["text"] == "Fleet"
    grid = position["GRID_ID"]["children"]
    assert [position[c]["type"] for c in grid] == ["HEADER", "ROW", "ROW", "TABS"]
    kpi_row = position[grid[2]]
    assert [position[c]["meta"]["width"] for c in kpi_row["children"]] == [3, 3, 3, 3]
    tabs = position[grid[3]]
    assert [position[t]["meta"]["text"] for t in tabs["children"]] == ["Charging", "Driving", "Efficiency"]
    assert check_position(position) == charts


def test_parents_chain_points_to_existing_nodes():
    position, _ = build_position(DASHBOARD_4)
    for key, node in position.items():
        if isinstance(node, dict):
            for parent in node.get("parents", []):
                assert parent in position, (key, parent)


def test_markdown_block_is_full_width_row():
    position, _ = build_position([{"markdown": "hi", "height": 10}])
    row = position[position["GRID_ID"]["children"][0]]
    md = position[row["children"][0]]
    assert row["type"] == "ROW" and md["type"] == "MARKDOWN"
    assert md["meta"] == {"code": "hi", "width": 12, "height": 10}


@pytest.mark.parametrize("blocks, message", [
    ([], "non-empty"),
    ([{"row": [{"chart": 1, "width": 8}, {"chart": 2, "width": 8}]}], "16 columns"),
    ([{"chart": 1}, {"chart": 1}], "placed twice"),
    ([{"row": [{"chart": 1, "width": 0}]}], "width"),
    ([{"chart": 1, "height": 0}], "height"),
    ([{"chart": "1"}], "chart id"),
    ([{"tabs": [{"blocks": [{"chart": 1}]}]}], "title"),
    ([{"header": "x", "size": "huge"}], "header size"),
    ([{"what": 1}], "unknown block"),
    ([{"row": [{"column": [{"column": []}]}]}], "column holds"),
])
def test_invalid_specs(blocks, message):
    with pytest.raises(LayoutError, match=message):
        build_position(blocks)


def test_default_widths_split_row():
    position, _ = build_position([{"row": [{"chart": 1}, {"chart": 2}, {"chart": 3}]}])
    row = position[position["GRID_ID"]["children"][0]]
    assert [position[c]["meta"]["width"] for c in row["children"]] == [4, 4, 4]


def test_check_position_rejects_dangling_child():
    with pytest.raises(LayoutError, match="not defined"):
        check_position({"ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
                        "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": ["ROW-x"]}})
