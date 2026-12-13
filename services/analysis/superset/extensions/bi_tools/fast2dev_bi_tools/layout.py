"""Build and check Superset dashboard layouts (``position_json``, version v2).

The grid is 12 columns wide; heights are in grid units of 8 px (50 ≈ a normal
chart). A layout spec is a list of blocks, top to bottom:

    {"header": "Charging", "size": "medium"}
    {"markdown": "Text", "height": 20}
    {"divider": true}
    {"row": [{"chart": 12, "width": 3, "height": 30},
             {"markdown": "Note", "width": 3},
             {"column": [{"chart": 13}, {"chart": 14}], "width": 6}]}
    {"tabs": [{"title": "Overview", "blocks": [...]}, ...]}
"""

from __future__ import annotations

from typing import Any

GRID_WIDTH = 12
DEFAULT_CHART_HEIGHT = 50
DEFAULT_MARKDOWN_HEIGHT = 30
MAX_HEIGHT = 400
_HEADER_SIZES = {"small": "SMALL_HEADER", "medium": "MEDIUM_HEADER", "large": "LARGE_HEADER"}
_TRANSPARENT = "BACKGROUND_TRANSPARENT"
_KNOWN_TYPES = {"ROOT", "GRID", "HEADER", "ROW", "COLUMN", "CHART", "MARKDOWN", "TABS", "TAB", "DIVIDER"}


class LayoutError(ValueError):
    """The layout spec or position_json is not valid."""


class _Builder:
    def __init__(self) -> None:
        self.nodes: dict[str, dict[str, Any]] = {}
        self.chart_ids: list[int] = []
        self._seq = 0

    def _add(self, kind: str, parents: list[str], meta: dict[str, Any] | None = None) -> str:
        self._seq += 1
        node_id = f"{kind}-f2-{self._seq}"
        self.nodes[node_id] = {
            "type": kind,
            "id": node_id,
            "children": [],
            "parents": list(parents),
            "meta": meta or {},
        }
        return node_id

    def _attach(self, parent: str, child: str) -> None:
        self.nodes[parent]["children"].append(child)

    @staticmethod
    def _width(cell: dict[str, Any], default: int) -> int:
        width = cell.get("width", default)
        if not isinstance(width, int) or not 1 <= width <= GRID_WIDTH:
            raise LayoutError(f"width must be a whole number from 1 to {GRID_WIDTH}, got {width!r}")
        return width

    @staticmethod
    def _height(cell: dict[str, Any], default: int) -> int:
        height = cell.get("height", default)
        if not isinstance(height, int) or not 1 <= height <= MAX_HEIGHT:
            raise LayoutError(f"height must be a whole number from 1 to {MAX_HEIGHT}, got {height!r}")
        return height

    def _leaf(self, cell: dict[str, Any], parent: str, parents: list[str], width: int) -> None:
        if "chart" in cell:
            chart_id = cell["chart"]
            if not isinstance(chart_id, int) or isinstance(chart_id, bool):
                raise LayoutError(f"chart must be a chart id (number), got {chart_id!r}")
            if chart_id in self.chart_ids:
                raise LayoutError(f"chart {chart_id} is placed twice; a dashboard can show a chart once")
            self.chart_ids.append(chart_id)
            node = self._add("CHART", parents, {
                "chartId": chart_id,
                "width": width,
                "height": self._height(cell, DEFAULT_CHART_HEIGHT),
            })
        elif "markdown" in cell:
            node = self._add("MARKDOWN", parents, {
                "code": str(cell["markdown"]),
                "width": width,
                "height": self._height(cell, DEFAULT_MARKDOWN_HEIGHT),
            })
        else:
            raise LayoutError(f"a row cell needs 'chart', 'markdown' or 'column': {cell!r}")
        self._attach(parent, node)

    def _row(self, cells: Any, parent: str, parents: list[str]) -> None:
        if not isinstance(cells, list) or not cells:
            raise LayoutError("'row' needs a non-empty list of cells")
        row = self._add("ROW", parents, {"background": _TRANSPARENT})
        self._attach(parent, row)
        inner = parents + [row]
        default = max(1, GRID_WIDTH // len(cells))
        total = 0
        for cell in cells:
            if not isinstance(cell, dict):
                raise LayoutError(f"row cells must be objects, got {cell!r}")
            width = self._width(cell, default)
            total += width
            if "column" in cell:
                items = cell["column"]
                if not isinstance(items, list) or not items:
                    raise LayoutError("'column' needs a non-empty list of cells")
                column = self._add("COLUMN", inner, {"width": width, "background": _TRANSPARENT})
                self._attach(row, column)
                for item in items:
                    if not isinstance(item, dict) or "column" in item:
                        raise LayoutError("a column holds charts and markdown only")
                    self._leaf(item, column, inner + [column], width)
            else:
                self._leaf(cell, row, inner, width)
        if total > GRID_WIDTH:
            raise LayoutError(f"row is {total} columns wide; the grid has {GRID_WIDTH}")

    def blocks(self, blocks: Any, parent: str, parents: list[str]) -> None:
        if not isinstance(blocks, list) or not blocks:
            raise LayoutError("a layout needs a non-empty list of blocks")
        for block in blocks:
            if not isinstance(block, dict):
                raise LayoutError(f"blocks must be objects, got {block!r}")
            if "header" in block:
                size = str(block.get("size", "medium")).lower()
                if size not in _HEADER_SIZES:
                    raise LayoutError(f"header size must be one of {sorted(_HEADER_SIZES)}")
                node = self._add("HEADER", parents, {
                    "text": str(block["header"]),
                    "headerSize": _HEADER_SIZES[size],
                    "background": _TRANSPARENT,
                })
                self._attach(parent, node)
            elif "markdown" in block:
                self._row([{**block, "width": GRID_WIDTH}], parent, parents)
            elif "chart" in block:
                self._row([{**block, "width": block.get("width", GRID_WIDTH)}], parent, parents)
            elif block.get("divider"):
                self._attach(parent, self._add("DIVIDER", parents))
            elif "row" in block:
                self._row(block["row"], parent, parents)
            elif "tabs" in block:
                tabs = block["tabs"]
                if not isinstance(tabs, list) or not tabs:
                    raise LayoutError("'tabs' needs a non-empty list of tabs")
                group = self._add("TABS", parents)
                self._attach(parent, group)
                for tab in tabs:
                    if not isinstance(tab, dict) or not tab.get("title"):
                        raise LayoutError("each tab needs a 'title' and 'blocks'")
                    node = self._add("TAB", parents + [group], {
                        "text": str(tab["title"]),
                        "defaultText": "Tab title",
                        "placeholder": "Tab title",
                    })
                    self._attach(group, node)
                    self.blocks(tab.get("blocks"), node, parents + [group, node])
            else:
                raise LayoutError(f"unknown block {block!r}; use header, markdown, chart, divider, row or tabs")


def build_position(blocks: list[dict[str, Any]], title: str = "") -> tuple[dict[str, Any], list[int]]:
    """Turn a layout spec into ``position_json`` and the chart ids it places."""
    builder = _Builder()
    builder.nodes["ROOT_ID"] = {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]}
    builder.nodes["GRID_ID"] = {"type": "GRID", "id": "GRID_ID", "children": [], "parents": ["ROOT_ID"]}
    builder.blocks(blocks, "GRID_ID", ["ROOT_ID", "GRID_ID"])
    position: dict[str, Any] = {"DASHBOARD_VERSION_KEY": "v2", **builder.nodes}
    position["HEADER_ID"] = {"id": "HEADER_ID", "type": "HEADER", "meta": {"text": title}}
    return position, builder.chart_ids


def check_position(position: Any) -> list[int]:
    """Check a raw ``position_json`` and return the chart ids it places."""
    if not isinstance(position, dict):
        raise LayoutError("position_json must be an object")
    for required in ("ROOT_ID", "GRID_ID"):
        if required not in position:
            raise LayoutError(f"position_json has no {required}")
    chart_ids: list[int] = []
    for key, node in position.items():
        if key in ("DASHBOARD_VERSION_KEY", "HEADER_ID"):
            continue
        if not isinstance(node, dict) or node.get("type") not in _KNOWN_TYPES:
            raise LayoutError(f"{key}: unknown component type {node.get('type') if isinstance(node, dict) else node!r}")
        if node.get("id") != key:
            raise LayoutError(f"{key}: id field must match its key")
        for child in node.get("children", []):
            if child not in position:
                raise LayoutError(f"{key}: child {child} is not defined")
        if node["type"] == "CHART":
            chart_id = (node.get("meta") or {}).get("chartId")
            if not isinstance(chart_id, int):
                raise LayoutError(f"{key}: meta.chartId must be a chart id")
            if chart_id in chart_ids:
                raise LayoutError(f"chart {chart_id} is placed twice")
            chart_ids.append(chart_id)
    return chart_ids
