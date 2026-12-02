# -*- coding: utf-8 -*-
"""卡 C：表格网格坐标（GridItem/Grid pattern → 元素 grid/table 字段）。

判据：
- dataitem/listitem/text/table 角色探测 GridItem（row/column/span）；
- table/datagrid/list 角色探测 Grid（row_count/column_count）；
- pattern 不可用/读取异常 → 不加键、不毁快照；
- 非表格角色不做无谓探测（反向控制：方法被调用即抛错）。
"""

from neurova.computer_use import desktop_uia


class _Rect:
    def __init__(self, left=0, top=0, right=80, bottom=24):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom


class _GridItem:
    def __init__(self, row=0, column=0, row_span=1, column_span=1):
        self.Row, self.Column = row, column
        self.RowSpan, self.ColumnSpan = row_span, column_span


class _Grid:
    def __init__(self, rows=3, columns=2):
        self.RowCount, self.ColumnCount = rows, columns


class _FakeCtrl:
    ProcessId = 4242
    NativeWindowHandle = 0
    IsEnabled = True
    HasKeyboardFocus = False

    def __init__(self, control_type="DataItemControl", name="A1", runtime_id=(42, 7)):
        self.ControlTypeName = control_type
        self.Name = name
        self.BoundingRectangle = _Rect()
        self._runtime_id = runtime_id

    def GetRuntimeId(self):
        return list(self._runtime_id)


class _GridItemCtrl(_FakeCtrl):
    def __init__(self, **kwargs):
        super().__init__(control_type=kwargs.pop("control_type", "DataItemControl"), **kwargs)

    def GetGridItemPattern(self):
        return _GridItem(row=1, column=2, row_span=1, column_span=2)


class _GridContainerCtrl(_FakeCtrl):
    def __init__(self, **kwargs):
        super().__init__(control_type=kwargs.pop("control_type", "TableControl"), **kwargs)

    def GetGridPattern(self):
        return _Grid(rows=4, columns=3)


def _info(ctrl):
    return desktop_uia.UiautomationBackend()._element_info(ctrl)


class TestGridItemCoordinates:
    def test_dataitem_reports_grid_position(self):
        info = _info(_GridItemCtrl())
        assert info is not None
        assert info["role"] == "dataitem"
        assert info["grid"] == {"row": 1, "column": 2, "row_span": 1, "column_span": 2}

    def test_text_item_can_be_grid_item(self):
        info = _info(_GridItemCtrl(control_type="TextControl", name="B1"))
        assert info["role"] == "text"
        assert info["grid"]["row"] == 1

    def test_grid_pattern_failure_does_not_break_element(self):
        class _BrokenCtrl(_FakeCtrl):
            def GetGridItemPattern(self):
                raise RuntimeError("pattern unavailable")

        info = _info(_BrokenCtrl())
        assert info is not None
        assert "grid" not in info

    def test_non_grid_role_does_not_probe(self):
        class _BombCtrl(_FakeCtrl):
            def GetGridItemPattern(self):
                raise AssertionError("非表格角色不应探测 GridItem")

            def GetGridPattern(self):
                raise AssertionError("非表格角色不应探测 Grid")

        info = _info(_BombCtrl(control_type="ButtonControl", name="确定"))
        assert info["role"] == "button"
        assert "grid" not in info and "table" not in info


class TestTableSize:
    def test_table_reports_grid_size(self):
        info = _info(_GridContainerCtrl())
        assert info["role"] == "table"
        assert info["table"] == {"row_count": 4, "column_count": 3}

    def test_datagrid_reports_grid_size(self):
        info = _info(_GridContainerCtrl(control_type="DataGridControl", name="数据"))
        assert info["role"] == "datagrid"
        assert info["table"]["row_count"] == 4

    def test_missing_grid_pattern_omits_table(self):
        info = _info(_FakeCtrl(control_type="ListControl", name="列表"))
        assert info["role"] == "list"
        assert "table" not in info
