"""牛马工作台入口：统一初始化主题、翻译、异常弹窗与主窗口。"""

from __future__ import annotations

import sys
import traceback

from PySide6.QtCore import QLibraryInfo, Qt, QTranslator
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from niuma.paths import app_icon_path, ensure_app_dirs
from niuma.ui.main_window import MainWindow
from niuma.ui.theme import apply_theme
from niuma.ui.worker_threads import WorkerThread
from niuma.version import APP_NAME, APP_VERSION


_TRANSLATOR: QTranslator | None = None


def _install_translations(app: QApplication) -> None:
    """加载 Qt 官方简体中文翻译（消息框按钮、文件对话框等）。"""
    global _TRANSLATOR
    translator = QTranslator(app)
    translations_path = QLibraryInfo.path(
        QLibraryInfo.LibraryPath.TranslationsPath
    )
    if translator.load("qtbase_zh_CN", translations_path):
        app.installTranslator(translator)
        _TRANSLATOR = translator  # 保持引用，避免被回收


def _install_exception_hook(app: QApplication) -> None:
    def _excepthook(exc_type, exc_value, exc_tb) -> None:
        tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        QMessageBox.critical(
            None,
            "未捕获异常",
            f"程序运行遇到未处理异常：\n{exc_value}\n\n详细信息：\n{tb_text[:1500]}",
        )

    sys.excepthook = _excepthook


def main() -> int:
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("NiuMaWorkbench")
    app.setApplicationDisplayName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)

    ensure_app_dirs()
    icon = QIcon(str(app_icon_path()))
    if not icon.isNull():
        app.setWindowIcon(icon)
    _install_translations(app)
    apply_theme(app)
    _install_exception_hook(app)
    app.aboutToQuit.connect(WorkerThread.wait_all)

    window = MainWindow()
    window.showMaximized()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
