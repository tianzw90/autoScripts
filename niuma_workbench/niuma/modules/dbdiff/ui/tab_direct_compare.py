"""页面 3：跨库结构与数据直接对比（左右双库选择、差异树、SQL 实时预览）。"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from niuma.modules.dbdiff.config.local_store import LocalStore
from niuma.modules.dbdiff.core.db_client import DBClient
from niuma.modules.dbdiff.core.export_builder import (
    build_fk_ordered_dml_script,
    order_tables_by_foreign_keys,
    split_act_export_groups,
)
from niuma.modules.dbdiff.core.models import (
    DataSourceConfig,
    MissingPrimaryKeyException,
    SchemaDiffResult,
    TableSchemaDiff,
)
from niuma.modules.dbdiff.core.schema_diff_engine import SchemaDiffEngine
from niuma.modules.dbdiff.core.sql_serializer import build_sql_filename
from niuma.modules.dbdiff.ui.dialog_pk_selector import PrimaryKeySelectorDialog
from niuma.modules.dbdiff.ui.schema_combo import populate_schema_combo
from niuma.ui.theme import GOLD, mark_kind, polish_combo
from niuma.ui.worker_threads import SqlSyntaxHighlighter, WorkerThread


class DirectCompareTab(QWidget):
    """跨库结构与数据直接对比页面。"""

    def __init__(
        self,
        store: LocalStore,
        log_fn: Callable[[str, str], None],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.log_fn = log_fn
        self.engine = SchemaDiffEngine()

        self._datasources: List[DataSourceConfig] = []
        self._last_result: Optional[SchemaDiffResult] = None
        self._custom_pk_map: Dict[str, List[str]] = {}
        self._worker: Optional[WorkerThread] = None

        self._init_ui()
        self.refresh_datasources()

    def _init_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # 顶部配置栏
        cfg_box = QGroupBox("跨库对比配置")
        cfg_layout = QVBoxLayout(cfg_box)
        cfg_layout.setContentsMargins(16, 18, 16, 14)
        cfg_layout.setSpacing(10)
        db_grid = QGridLayout()
        db_grid.setHorizontalSpacing(8)
        db_grid.setVerticalSpacing(8)
        db_grid.setColumnStretch(1, 3)
        db_grid.setColumnStretch(3, 2)

        db_grid.addWidget(QLabel("<b>源库 Source（基准）：</b>"), 0, 0)
        self.cb_src_ds = QComboBox()
        self.cb_src_ds.currentIndexChanged.connect(
            lambda: self._load_schemas(self.cb_src_ds, self.cb_src_schema)
        )
        db_grid.addWidget(self.cb_src_ds, 0, 1)
        db_grid.addWidget(QLabel("Schema："), 0, 2)
        self.cb_src_schema = QComboBox()
        db_grid.addWidget(self.cb_src_schema, 0, 3)

        db_grid.addWidget(QLabel("<b>目标库 Target（待同步）：</b>"), 1, 0)
        self.cb_tgt_ds = QComboBox()
        self.cb_tgt_ds.currentIndexChanged.connect(
            lambda: self._load_schemas(self.cb_tgt_ds, self.cb_tgt_schema)
        )
        db_grid.addWidget(self.cb_tgt_ds, 1, 1)
        db_grid.addWidget(QLabel("Schema："), 1, 2)
        self.cb_tgt_schema = QComboBox()
        db_grid.addWidget(self.cb_tgt_schema, 1, 3)
        cfg_layout.addLayout(db_grid)

        opt_row = QHBoxLayout()
        opt_row.setSpacing(14)
        self.chk_ddl = QCheckBox("表结构对比 (DDL)")
        self.chk_ddl.setChecked(True)
        self.chk_dml = QCheckBox("表数据对比 (DML)")
        self.chk_dml.setChecked(True)
        self.chk_danger = QCheckBox("激活高危删除语句 (DROP TABLE/COLUMN)")
        self.chk_danger.setObjectName("chkDanger")
        self.chk_danger.setChecked(False)
        self.chk_danger.toggled.connect(self._refresh_current_sql_preview)

        self.btn_compare = QPushButton("开始全局对比")
        mark_kind(self.btn_compare, "primary")
        self.btn_compare.clicked.connect(self._on_run_compare)

        opt_row.addWidget(self.chk_ddl)
        opt_row.addWidget(self.chk_dml)
        opt_row.addWidget(self.chk_danger)
        opt_row.addStretch()
        opt_row.addWidget(self.btn_compare)
        cfg_layout.addLayout(opt_row)
        root.addWidget(cfg_box)

        # 中部双栏对比视图
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.diff_tree = QTreeWidget()
        self.diff_tree.setHeaderLabels(["差异对象 / 明细"])
        self.diff_tree.setAlternatingRowColors(True)
        self.diff_tree.setUniformRowHeights(True)
        self.diff_tree.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.diff_tree.currentItemChanged.connect(self._on_tree_item_changed)
        splitter.addWidget(self.diff_tree)

        self.sql_preview = QPlainTextEdit()
        self.sql_preview.setObjectName("sqlPreview")
        self.sql_preview.setReadOnly(True)
        self.sql_preview.setPlaceholderText("点击左侧差异表节点，实时预览同步 DDL + DML 脚本...")
        SqlSyntaxHighlighter(self.sql_preview.document())
        splitter.addWidget(self.sql_preview)
        splitter.setSizes([420, 780])
        root.addWidget(splitter, 1)

        # 底部导出栏
        bottom_card = QFrame()
        bottom_card.setObjectName("card")
        bot_row = QHBoxLayout(bottom_card)
        bot_row.setContentsMargins(14, 10, 14, 10)
        bot_row.setSpacing(8)
        self.lbl_summary = QLabel("变更 0 表 · DDL 0 · DML 0")
        self.lbl_summary.setObjectName("summaryLabel")
        bot_row.addWidget(self.lbl_summary)
        bot_row.addSpacing(8)

        bot_row.addWidget(QLabel("文件前缀："))
        self.ed_export_prefix = QLineEdit("V0.0.1")
        self.ed_export_prefix.setFixedWidth(72)
        bot_row.addWidget(self.ed_export_prefix)

        bot_row.addWidget(QLabel("导出版本号："))
        self.ed_export_ver = QLineEdit(datetime.now().strftime("%Y%m%d"))
        self.ed_export_ver.setFixedWidth(100)
        self.ed_export_ver.setPlaceholderText("例如 20261130")
        bot_row.addWidget(self.ed_export_ver)

        bot_row.addStretch()
        self.btn_export = QPushButton("导出完整同步 SQL 脚本")
        self.btn_export_multi = QPushButton("按表拆分 .sql")
        self.btn_export.clicked.connect(self._on_export_full)
        self.btn_export_multi.clicked.connect(self._on_export_multi)
        bot_row.addWidget(self.btn_export)
        bot_row.addWidget(self.btn_export_multi)
        root.addWidget(bottom_card)

        for combo in (
            self.cb_src_ds,
            self.cb_src_schema,
            self.cb_tgt_ds,
            self.cb_tgt_schema,
        ):
            polish_combo(combo, 10)

    def refresh_datasources(self) -> None:
        self._datasources = self.store.list_datasources()
        for combo in (self.cb_src_ds, self.cb_tgt_ds):
            prev = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            for ds in self._datasources:
                combo.addItem(f"[{ds.db_type}] {ds.conn_name}", ds.id)
            if prev is not None:
                idx = combo.findData(prev)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
            combo.blockSignals(False)
        # 模块页尚未显示时不要自动建立数据库连接，避免启动即占用后台线程；
        # 首次显示或数据源变化时再加载模式。
        if self.isVisible():
            self._load_schemas(self.cb_src_ds, self.cb_src_schema)
            self._load_schemas(self.cb_tgt_ds, self.cb_tgt_schema)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        super().showEvent(event)
        if getattr(self, "_schemas_initialized", False):
            return
        self._schemas_initialized = True
        self._load_schemas(self.cb_src_ds, self.cb_src_schema)
        self._load_schemas(self.cb_tgt_ds, self.cb_tgt_schema)

    def _get_ds(self, ds_id: Optional[int]) -> Optional[DataSourceConfig]:
        for ds in self._datasources:
            if ds.id == ds_id:
                return ds
        return None

    def _load_schemas(self, ds_combo: QComboBox, schema_combo: QComboBox) -> None:
        ds = self._get_ds(ds_combo.currentData())
        schema_combo.clear()
        if not ds:
            return

        def _fetch() -> List[str]:
            with DBClient(ds) as client:
                return client.list_schemas()

        worker = WorkerThread(_fetch)
        worker.finished_signal.connect(
            lambda schemas, sc=schema_combo, pref=ds.default_schema, dbn=ds.db_or_service: self._fill_schemas(
                sc, schemas, pref, dbn
            )
        )
        worker.error_signal.connect(
            lambda err: self.log_fn("ERROR", f"加载 Schema 失败：{err[0]}")
        )
        setattr(ds_combo, "_schema_worker", worker)
        worker.start()

    @staticmethod
    def _fill_schemas(
        combo: QComboBox,
        schemas: List[str],
        preferred: str = "",
        db_name: str = "",
    ) -> None:
        populate_schema_combo(combo, schemas, preferred, db_name)

    def _on_run_compare(self) -> None:
        src_ds = self._get_ds(self.cb_src_ds.currentData())
        tgt_ds = self._get_ds(self.cb_tgt_ds.currentData())
        src_schema = self.cb_src_schema.currentText().strip()
        tgt_schema = self.cb_tgt_schema.currentText().strip()
        if not src_ds or not tgt_ds or not src_schema or not tgt_schema:
            QMessageBox.warning(self, "提示", "请先完整选择源库与目标库及对应 Schema。")
            return

        self.btn_compare.setEnabled(False)
        compare_ddl = self.chk_ddl.isChecked()
        compare_dml = self.chk_dml.isChecked()
        pk_map = dict(self._custom_pk_map)

        def _do_compare(log_cb=None) -> SchemaDiffResult:
            with DBClient(src_ds) as s_client, DBClient(tgt_ds) as t_client:
                return self.engine.compare_schemas(
                    source_client=s_client,
                    source_schema=src_schema,
                    target_client=t_client,
                    target_schema=tgt_schema,
                    compare_ddl=compare_ddl,
                    compare_dml=compare_dml,
                    custom_pk_map=pk_map,
                    log_cb=log_cb,
                    include_schema=False,
                )

        self._worker = WorkerThread(_do_compare, pass_log_cb=True)
        self._worker.log_signal.connect(self.log_fn)
        self._worker.finished_signal.connect(self._on_compare_done)
        self._worker.error_signal.connect(self._on_compare_err)
        self._worker.start()

    def _on_compare_done(self, result: SchemaDiffResult) -> None:
        self.btn_compare.setEnabled(True)
        self._last_result = result
        self.diff_tree.clear()
        self.sql_preview.clear()

        groups: Dict[str, QTreeWidgetItem] = {
            "ONLY_SOURCE": QTreeWidgetItem(["仅源库存在（需建表）"]),
            "SCHEMA_DIFF": QTreeWidgetItem(["结构 / 字段有差异"]),
            "DATA_ONLY": QTreeWidgetItem(["仅数据有差异"]),
            "ONLY_TARGET": QTreeWidgetItem(["目标库多余（需删表）"]),
        }

        ddl_count = 0
        dml_count = 0
        changed_tables = 0
        warning_count = 0
        chunked_count = 0

        for td in result.table_diffs:
            if td.diff_category == "SAME":
                continue
            changed_tables += 1
            ddl_count += len(td.create_sqls) + len(td.alter_sqls) + len(td.drop_sqls)
            if td.data_diff:
                dml_count += (
                    td.data_diff.insert_count
                    + td.data_diff.update_count
                    + td.data_diff.delete_count
                )
                warning_count += len(td.data_diff.warnings)
                chunked_count += td.data_diff.chunked_count
                for warning in td.data_diff.warnings:
                    self.log_fn("WARNING", f"表 {td.table_name}: {warning}")
                if td.data_diff.chunked_count:
                    self.log_fn(
                        "INFO",
                        f"表 {td.table_name}: {td.data_diff.chunked_count} 行大 BLOB "
                        "使用 PL/SQL 分块导出。",
                    )

            if td.diff_category == "ONLY_SOURCE":
                parent = groups["ONLY_SOURCE"]
            elif td.diff_category == "ONLY_TARGET":
                parent = groups["ONLY_TARGET"]
            elif td.has_ddl_changes:
                parent = groups["SCHEMA_DIFF"]
            else:
                parent = groups["DATA_ONLY"]

            title = f"{td.table_name} ({td.table_comment})" if td.table_comment else td.table_name
            node = QTreeWidgetItem([title])
            node.setData(0, Qt.ItemDataRole.UserRole, td)
            for msg in td.detail_messages:
                child = QTreeWidgetItem([msg])
                child.setData(0, Qt.ItemDataRole.UserRole, td)
                node.addChild(child)
            parent.addChild(node)

        for g in groups.values():
            if g.childCount() > 0:
                g.setText(0, f"{g.text(0)} ({g.childCount()})")
                g.setForeground(0, QBrush(QColor(GOLD)))
                self.diff_tree.addTopLevelItem(g)
                g.setExpanded(True)

        summary = f"变更 {changed_tables} 表 · DDL {ddl_count} · DML {dml_count}"
        if chunked_count:
            summary += f" · 分块 {chunked_count} 行"
        if warning_count:
            summary += f" · 警告 {warning_count}"
        self.lbl_summary.setText(summary)
        self.log_fn("INFO", f"全局对比完成：发现 {changed_tables} 张变更表。")

    def _on_compare_err(self, err_info: tuple) -> None:
        self.btn_compare.setEnabled(True)
        exc, _tb = err_info
        if isinstance(exc, MissingPrimaryKeyException):
            dlg = PrimaryKeySelectorDialog(exc.table_name, exc.columns, self)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self._custom_pk_map[exc.table_name.upper()] = dlg.selected_columns()
                self._on_run_compare()
                return
        self.log_fn("ERROR", f"跨库对比失败：{exc}")
        QMessageBox.critical(self, "对比失败", str(exc))

    def _on_tree_item_changed(self, current: QTreeWidgetItem, _prev: QTreeWidgetItem) -> None:
        if current is None:
            return
        td = current.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(td, TableSchemaDiff):
            self.sql_preview.setPlainText(
                td.render_table_sql(include_dangerous_drops=self.chk_danger.isChecked())
            )

    def _refresh_current_sql_preview(self) -> None:
        cur = self.diff_tree.currentItem()
        if cur is not None:
            self._on_tree_item_changed(cur, None)

    def _on_export_full(self) -> None:
        if not self._last_result:
            QMessageBox.information(self, "提示", "请先执行全局对比。")
            return
        include_danger = self.chk_danger.isChecked()
        target_ds, target_schema = self._target_export_context()
        foreign_keys = self._load_target_foreign_keys(target_ds, target_schema)
        script = self._last_result.build_full_sync_script(
            include_dangerous_drops=include_danger,
            foreign_keys=foreign_keys,
            include_commit=False,
        )
        if not script.strip():
            QMessageBox.information(self, "提示", "源库与目标库完全一致，无需导出同步脚本。")
            return
        changed = self._last_result.changed_tables
        if len(changed) == 1:
            label = changed[0].table_comment or changed[0].table_name
        else:
            label = "跨库同步脚本"
        default_name = build_sql_filename(
            self.ed_export_prefix.text(),
            self.ed_export_ver.text(),
            label,
        )
        path, _ = QFileDialog.getSaveFileName(
            self, "导出完整同步 SQL 脚本", default_name, "SQL Files (*.sql)"
        )
        if not path:
            return
        Path(path).write_text(script, encoding="utf-8")
        self.log_fn("INFO", f"已导出完整同步脚本至：{path}")
        QMessageBox.information(self, "导出成功", f"已保存至：\n{path}")

    def _target_export_context(self):
        target_ds = self._get_ds(self.cb_tgt_ds.currentData())
        target_schema = self.cb_tgt_schema.currentText().strip()
        return target_ds, target_schema

    def _load_target_foreign_keys(self, ds, schema):
        if not ds or not schema:
            return []
        try:
            with DBClient(ds) as client:
                return client.list_foreign_keys(schema)
        except Exception as exc:
            self.log_fn(
                "WARNING", f"读取目标库外键依赖失败，将按表名排序：{exc}"
            )
            return []

    def _build_merged_act_script(
        self,
        diffs: List[TableSchemaDiff],
        ordered_names: List[str],
        include_danger: bool,
    ) -> str:
        lookup = {td.table_name.upper(): td for td in diffs}
        ordered = [
            lookup[name.upper()] for name in ordered_names if name.upper() in lookup
        ]
        lines: List[str] = []

        # DDL：父表优先
        for td in ordered:
            if td.create_sqls:
                lines.append(f"-- [新建表] {td.table_name}")
                lines.extend(td.create_sqls)
            if td.alter_sqls:
                lines.append(f"-- [结构变更] {td.table_name}")
                lines.extend(td.alter_sqls)

        # DML：INSERT/UPDATE 父表优先，DELETE 子表优先
        data_results = {
            td.table_name: td.data_diff for td in ordered if td.data_diff
        }
        if data_results:
            dml = build_fk_ordered_dml_script(
                data_results,
                [td.table_name for td in ordered],
                title="ACT 相关表增量数据（已按外键依赖排序）",
                include_commit=False,
            )
            if dml.strip():
                lines.append(dml)

        # DROP：子表优先
        for td in reversed(ordered):
            if td.drop_sqls:
                lines.append(f"-- [高危清理] {td.table_name}")
                for stmt in td.drop_sqls:
                    if include_danger and stmt.startswith("-- "):
                        lines.append(stmt[3:])
                    else:
                        lines.append(stmt)

        return "\n".join(lines)

    def _on_export_multi(self) -> None:
        if not self._last_result:
            QMessageBox.information(self, "提示", "请先执行全局对比。")
            return
        changed = self._last_result.changed_tables
        if not changed:
            QMessageBox.information(self, "提示", "源库与目标库完全一致，无需导出同步脚本。")
            return
        out_dir = QFileDialog.getExistingDirectory(self, "选择导出目录")
        if not out_dir:
            return
        out_path = Path(out_dir)
        prefix = self.ed_export_prefix.text()
        ver = self.ed_export_ver.text()
        include_danger = self.chk_danger.isChecked()
        export_time = datetime.now()

        def _next_filename(label: str, fallback: str) -> str:
            """同批文件共用导出时刻；重名时顺延 1 秒，仍保持时分秒格式。"""
            nonlocal export_time
            while True:
                fname = build_sql_filename(
                    prefix,
                    ver,
                    label,
                    fallback,
                    timestamp=export_time.strftime("%H%M%S"),
                )
                if not (out_path / fname).exists():
                    return fname
                export_time += timedelta(seconds=1)

        td_lookup = {td.table_name.upper(): td for td in changed}
        table_names = [td.table_name for td in changed]
        target_ds, target_schema = self._target_export_context()
        foreign_keys = (
            self._load_target_foreign_keys(target_ds, target_schema)
            if len(table_names) > 1
            else []
        )
        ordered_names = order_tables_by_foreign_keys(table_names, foreign_keys)
        before, act_names, after = split_act_export_groups(
            ordered_names, foreign_keys
        )

        file_count = 0
        exported_tables = 0

        def _write_table_file(table_name: str) -> None:
            nonlocal file_count, exported_tables
            td = td_lookup.get(table_name.upper())
            if td is None:
                return
            sql_body = td.render_table_sql(
                include_dangerous_drops=include_danger
            ).strip()
            if not sql_body:
                return
            fname = _next_filename(td.table_comment, td.table_name)
            (out_path / fname).write_text(f"{sql_body}\n", encoding="utf-8")
            file_count += 1
            exported_tables += 1

        for table_name in before:
            _write_table_file(table_name)

        if act_names:
            act_diffs = [
                td_lookup[name.upper()]
                for name in act_names
                if name.upper() in td_lookup
            ]
            content = self._build_merged_act_script(
                act_diffs, act_names, include_danger
            )
            if content.strip():
                fname = _next_filename("ACT流程表增量", "ACT")
                (out_path / fname).write_text(content + "\n", encoding="utf-8")
                file_count += 1
                exported_tables += len(act_diffs)

        for table_name in after:
            _write_table_file(table_name)

        merged_note = (
            f"，其中 {len(act_names)} 张 ACT 表已合并为 1 个文件"
            if act_names
            else ""
        )
        self.log_fn(
            "INFO",
            f"已导出 {file_count} 个同步 SQL 文件（覆盖 {exported_tables} 张表）"
            f"{merged_note}至：{out_dir}",
        )
        QMessageBox.information(
            self,
            "导出成功",
            f"已导出 {file_count} 个文件（覆盖 {exported_tables} 张表）"
            f"{merged_note}至：\n{out_dir}",
        )
