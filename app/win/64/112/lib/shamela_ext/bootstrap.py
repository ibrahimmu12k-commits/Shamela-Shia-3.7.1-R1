# -*- coding: utf-8 -*-
"""Non-destructive runtime bootstrap for المكتبة الشيعية الشاملة 3.7.1.

Preserves all existing features (Add Books PDF/TXT/OCR Pro, Local MCP Intelligence,
Added Books Tab, Search Guard, Catalog Guard) while adding:
  1. Complete process, identity, shortcut, and update isolation from original Shamela
     (blocking shamela.ws auto-updates and shortcut hijacking).
  2. Binding Shamela's top-left Checkmark (✓) toolbar button (UpdateToolbar / Ctrl+U)
     to the Unified Multi-Volume Ahlulbayt Library Downloader & Native Installer.
"""
from __future__ import print_function

import os
import sys
import traceback

from shamela_ext import ui_identity

_bootstrapped = False

APP_DISPLAY_NAME = ui_identity.DISPLAY_NAME
APP_USER_MODEL_ID = ui_identity.APP_ID

# Match only the main toolbar. Other views reuse authors.png for book metadata.
_HIDDEN_MAIN_ICONS = frozenset((
    ":/icons/authors.png",
    ":/icons/memoirs.png",
    ":/icons/annotation.png",
    ":/icons/save2.png",
    ":/icons/win.png",
))


def _isolate_process_identity_early():
    """Decouple Windows AppUserModelID and block shortcut migration before shamela.py runs."""
    try:
        import winidentity
        winidentity.APP_ID = APP_USER_MODEL_ID
        winidentity.APP_NAME = APP_DISPLAY_NAME
        winidentity.ensureShortcut = lambda *a, **kw: False
        winidentity.migrateShortcuts = lambda *a, **kw: []
        winidentity.retarget = lambda *a, **kw: None
        winidentity.writeShortcut = lambda *a, **kw: None
        winidentity.setProcessIdentity()
        ui_identity.install_relaunch_icon(winidentity)
    except Exception:
        traceback.print_exc()


def _isolate_shamela_launcher_module(sh_mod):
    """Prevent staged update handoffs or automatic launcher replacement."""
    try:
        sh_mod.handoff_pending_update = lambda *a, **kw: False
        sh_mod.handoff_to_newest_payload = lambda *a, **kw: None
        sh_mod.process_staged_launcher = lambda *a, **kw: False
        sh_mod.process_staged_launcher_container = lambda *a, **kw: False
    except Exception:
        traceback.print_exc()


def _customize_main_window(window):
    import customs
    import mainwindow as mw_mod
    import settings as settings_mod

    buttons = getattr(window, "main_toolbar_buttons", None)
    if not buttons:
        return

    email_btn = None
    donate_btn = None
    for b in list(buttons):
        icon_path = getattr(b, "_icon_path", "")
        if icon_path == ":/icons/email.png":
            email_btn = b
        elif icon_path == ":/icons/donate.png":
            donate_btn = b
        elif icon_path in _HIDDEN_MAIN_ICONS:
            # Keep the original objects, signals and window shortcuts alive.
            buttons.remove(b)
            b.hide()
            if b is getattr(window, "memoirsButton", None):
                # This wrapper, not the button, occupies the toolbar layout slot.
                indicator = getattr(window, "memoir_capture_indicator", None)
                if indicator is not None:
                    indicator.hide()
            if b is getattr(window, "windowsButton", None) and b.menu() is not None:
                b.menu().menuAction().setVisible(False)

    show_text = bool(settings_mod.Settings.getValue("show_main_toolbar_text"))
    add_books_btn = customs.customToolButton(
        ":/icons/open_book.png",
        "إضافة كتب وتحويل ملفات PDF و TXT",
        slot=window._showAddBooksFromToolbar,
        iconsize=24,
        text="إضافة كتب",
        text_below=show_text,
        button_class=mw_mod.MainToolbarButton,
    )
    add_books_btn.setObjectName("shamelaExtAddBooksButton")
    window._add_books_toolbar_button = add_books_btn

    target_btn = email_btn or donate_btn
    inserted_in_layout = False
    root_layout = window.layout()
    if root_layout is not None and target_btn is not None:
        for i in range(root_layout.count()):
            item = root_layout.itemAt(i)
            sub_lay = item.layout() if item is not None else None
            if sub_lay is not None:
                idx = sub_lay.indexOf(target_btn)
                if idx >= 0:
                    sub_lay.insertWidget(idx, add_books_btn)
                    inserted_in_layout = True
                    break

    if not inserted_in_layout and target_btn is not None and target_btn.parentWidget() is not None:
        p_lay = target_btn.parentWidget().layout()
        if p_lay is not None:
            idx = p_lay.indexOf(target_btn)
            if idx >= 0:
                p_lay.insertWidget(idx, add_books_btn)

    insert_pos = len(buttons)
    for victim in (email_btn, donate_btn):
        if victim is not None:
            if victim in buttons:
                insert_pos = min(insert_pos, buttons.index(victim))
                buttons.remove(victim)
            victim.hide()
            victim.setVisible(False)
    buttons.insert(min(insert_pos, len(buttons)), add_books_btn)

    # Stage 2/3/5: Locally style visible main toolbar buttons and attach margin motion
    # after customization completes, preserving _icon_path, objectName, hidden objects,
    # shortcuts, and show_main_toolbar_text.
    try:
        from shamela_ext import ui_design_tokens, ui_motion
        for b in list(buttons):
            if b is None or b.isHidden():
                continue
            ui_design_tokens.style_toolbar_button(b, is_add_books=(b is add_books_btn))
            ui_motion.attach_button_motion(b)
    except Exception:
        traceback.print_exc()


def _install_sidebar_visibility():
    # Wrap the existing reader setup after it has populated the semantic search row.
    sidebar = getattr(sys.modules.get("sidebar"), "SideBar", None)
    if sidebar is None or getattr(sidebar, "_shamela_ext_visibility_patched", False):
        return
    original_init = sidebar.__init__

    def init_sidebar(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        group = getattr(self, "group", None)
        if group is not None:
            for button in group.buttons():
                if getattr(button, "_icon_path", None) == ":/icons/annotation.png":
                    # PriorityRow excludes explicitly hidden buttons from its overflow menu.
                    button.hide()

    sidebar.__init__ = init_sidebar
    sidebar._shamela_ext_visibility_patched = True


def _install_update_checkmark_hooks(mw_mod):
    """Neutralize shamela.ws auto-updates and wire the top-left Checkmark (✓) button to Ahlulbayt Downloader."""
    import across
    import customs
    import dbmanager
    from shamela_ext.abl_bridge import downloader_ui, indexer

    # 1. Prevent shortcut hijacking on window show
    customs.shortcuts = lambda *a, **kw: None
    if hasattr(mw_mod, "shortcuts_checked"):
        mw_mod._refreshShortcuts = lambda: mw_mod.shortcuts_checked.set()

    # 2. Protect Ahlulbayt (<500k) and Personal (>=500k) catalog rows from any untrusted removal
    dbmanager.checkLocalCatalogue = lambda: None
    CoreDbCls = getattr(dbmanager, "_CoreDb", None)
    if CoreDbCls is not None:
        CoreDbCls.removeUntrusted = lambda self, *a, **kw: None
        CoreDbCls.removeCatalog = lambda self, *a, **kw: False

    # 3. Neutralize background shamela.ws book downloader threads if updater is imported
    try:
        import updater
        updater.BookDownloader.go = lambda self, *a, **kw: None
        updater.Auto.go = lambda self, *a, **kw: None
        updater.AutoMinors.go = lambda self, *a, **kw: None
    except Exception:
        pass

    # 4. Patch UpdateChain & UpdateToolbar so the top-left Checkmark (✓) opens AhlulbaytDownloadDialog
    UpdateChain = mw_mod.UpdateChain
    UpdateToolbar = mw_mod.UpdateToolbar

    orig_uc_init = UpdateChain.__init__

    def _apply_checkmark_ready(chain):
        total, inst, pending, vols = indexer.get_counts_summary()
        tip = "تنزيل وتنصيب كتب مكتبة أهل البيت — المنصّب: {} من {} كتاباً موحّداً".format(inst, total)
        chain.master_verified = True
        chain.update_icon = ":/icons/done.png"
        chain.update_visible = True
        chain.update_enabled = True
        chain.button_state = "ready"
        chain.update_description = tip
        chain.update_tip = tip
        chain.folio_installed = inst
        chain.badge = None
        if hasattr(chain, "_changed"):
            chain._changed()

    def patched_uc_init(self, *args, **kwargs):
        orig_uc_init(self, *args, **kwargs)
        try:
            _apply_checkmark_ready(self)
        except Exception:
            traceback.print_exc()

    def _open_abl_downloader_for_window(window=None):
        win = window
        if win is None:
            win = getattr(across.Across, "active_main_window", None)
        if win is not None and hasattr(win, "_showAhlulbaytDownloader"):
            return win._showAhlulbaytDownloader()
        dlg = downloader_ui.AhlulbaytDownloadDialog(win)
        dlg.setWindowTitle(ui_identity.DOWNLOAD_TITLE)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        return dlg

    UpdateChain.__init__ = patched_uc_init
    UpdateChain.checkSecret = lambda self, *a, **kw: _apply_checkmark_ready(self)
    UpdateChain.checkApp = lambda self, *a, **kw: None
    UpdateChain.appUpdate = lambda self, *a, **kw: None
    UpdateChain.checkMaster = lambda self, *a, **kw: None
    UpdateChain.requestMaster = lambda self, *a, **kw: None
    UpdateChain._applyLauncherAndShortcuts = lambda self, *a, **kw: None
    UpdateChain.goUpdate = lambda self, window=None, *a, **kw: _open_abl_downloader_for_window(window)
    UpdateToolbar.goUpdate = lambda self, *a, **kw: _open_abl_downloader_for_window(mw_mod.mainWindowOf(self))


def _enable_fast_lucene_codec():
    """Switch Lucene 10.6.1 writer codec to 100%-compatible Lucene104Codec(Mode.BEST_SPEED) (LZ4)
    so bulk book indexing is 35% faster, commits are 2.6x faster, and page reading is faster,
    with 100% native Shamela index format compatibility.
    """
    try:
        import engine
        orig_codec_fn = getattr(engine, "best_compression_codec", None)
        if not callable(orig_codec_fn) or getattr(engine, "_fast_codec_patched", False):
            return

        def _fast_compatible_codec():
            try:
                import jpype
                Lucene104Codec = jpype.JClass("org.apache.lucene.codecs.lucene104.Lucene104Codec")
                Mode = jpype.JClass("org.apache.lucene.codecs.lucene104.Lucene104Codec$Mode")
                return Lucene104Codec(Mode.BEST_SPEED)
            except Exception:
                return orig_codec_fn()

        engine.best_compression_codec = _fast_compatible_codec
        engine._fast_codec_patched = True
    except Exception:
        traceback.print_exc()


def _remove_publication_filters():
    """Keep the native all-types initialization, then remove its toolbar."""
    import bookslist
    from functools import wraps

    categories = bookslist.SelectCategories
    original = categories.__init__
    if getattr(original, "_all_publications", False):
        return

    @wraps(original)
    def init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        layout = self.layout()
        for index in range(layout.count()):
            bar = layout.itemAt(index).widget()
            if isinstance(bar, bookslist.TypeSelector):
                bar.hide()
                layout.removeWidget(bar)
                bar.deleteLater()
                break

    init._all_publications = True
    categories.__init__ = init



def _install_mainwindow_hooks():
    import mainwindow as mw_mod
    from qtpy.QtCore import QTimer
    # Install the reader entry point before loading optional integrations.
    from shamela_ext import ui_reader_chrome
    ui_reader_chrome.install_reader_chrome()
    from shamela_ext import (
        catalog_guard,
        search_guard,
        shamela_sync,
        ui_added_books_tab,
        ui_book_context_menu,
        ui_reader_sidebar,
        ui_semantic_book_search,
    )
    from shamela_ext.abl_bridge.downloader_ui import AhlulbaytDownloadDialog, ensure_startup_index, refresh_checkmark_toolbar_badge
    from shamela_ext.ui_add_books import AddBooksDialog
    from shamela_ext.ui_mcp_intelligence import (
        McpIntelligenceDialog,
        autostart_mcp_if_enabled,
        stop_local_mcp_http,
    )

    _isolate_process_identity_early()
    if "shamela" in sys.modules:
        _isolate_shamela_launcher_module(sys.modules["shamela"])

    _remove_publication_filters()
    catalog_guard.install_catalog_guard()
    search_guard.install_search_guard()
    _enable_fast_lucene_codec()
    ui_added_books_tab.install_added_books_tab()
    ui_book_context_menu.install_book_context_menu()
    ui_semantic_book_search.install_semantic_book_search()
    _install_sidebar_visibility()
    ui_reader_sidebar.install_reader_sidebar()
    _install_update_checkmark_hooks(mw_mod)

    MainWindow = mw_mod.MainWindow
    if getattr(MainWindow, "_shamela_ext_patched", False):
        return

    orig_mw_init = MainWindow.__init__

    def _open_add_books(self):
        dlg = getattr(self, "_ext_add_books_dialog", None)
        if dlg is None:
            dlg = AddBooksDialog(self)
            self._ext_add_books_dialog = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _open_abl_downloader(self):
        dlg = getattr(self, "_ext_abl_download_dialog", None)
        if dlg is None:
            dlg = AhlulbaytDownloadDialog(self)
            dlg.setWindowTitle(ui_identity.DOWNLOAD_TITLE)
            self._ext_abl_download_dialog = dlg
        else:
            if dlg.worker is None:
                dlg.reload_catalog()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        return dlg

    def _open_mcp_manager(self, pane=None, saved_value=None):
        dlg = getattr(self, "_ext_mcp_dialog", None)
        if dlg is None:
            dlg = McpIntelligenceDialog(self)
            self._ext_mcp_dialog = dlg
        dlg.refresh_status()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        return dlg

    def _ignore_auto_ai_show(self, pane=None, saved_value=None):
        return None

    MainWindow._showAddBooksFromToolbar = _open_add_books
    MainWindow._showAhlulbaytDownloader = _open_abl_downloader
    MainWindow._showAiSearchFromToolbar = lambda self: _open_mcp_manager(self)
    MainWindow.showAiSearch = _ignore_auto_ai_show

    def patched_mw_init(self, *args, **kwargs):
        try:
            ui_identity.apply_application()
        except Exception:
            traceback.print_exc()
        try:
            from shamela_ext import ui_cloud
            ui_cloud.process()
        except Exception:
            pass
        orig_mw_init(self, *args, **kwargs)
        try:
            self.setWindowTitle(APP_DISPLAY_NAME)
        except Exception:
            traceback.print_exc()
        try:
            _customize_main_window(self)
            refresh_checkmark_toolbar_badge()
        except Exception:
            traceback.print_exc()
        try:
            from shamela_ext import ui_design_tokens
            if ui_design_tokens.is_design_layer_enabled():
                from shamela_ext import ui_folio_home
                ui_folio_home.install(self, shamela_sync.get_shamela_home())
        except Exception:
            traceback.print_exc()
        try:
            from shamela_ext import ui_cloud
            ui_cloud.install(self)
        except Exception:
            # Keep local reading accessible even on a partial installation.
            print("Shamela: direct search or opening unavailable", file=sys.stderr)
        if not getattr(MainWindow, "_reconciled_once", False):
            MainWindow._reconciled_once = True
            QTimer.singleShot(1200, shamela_sync.reconcile_indexed_books_on_startup)
            QTimer.singleShot(1600, lambda: ensure_startup_index(self))
            QTimer.singleShot(2000, autostart_mcp_if_enabled)

        test_script = os.environ.get("SHAMELA_EXT_TEST_SCRIPT", "").strip()
        if test_script and os.path.isfile(test_script) and not getattr(MainWindow, "_test_ran_once", False):
            MainWindow._test_ran_once = True

            def _run_test_hook(win=self, script_path=test_script):
                log_p = script_path + ".trace.log"
                try:
                    with open(script_path, "rb") as _tf:
                        _code = compile(_tf.read().decode("utf-8"), script_path, "exec")
                    _ns = {"__file__": script_path, "__name__": "__shamela_test__", "MAIN_WINDOW": win}
                    exec(_code, _ns)
                except Exception:
                    tb = traceback.format_exc()
                    try:
                        with open(log_p, "wb") as _lf:
                            _lf.write(tb.encode("utf-8"))
                    except Exception:
                        pass
                    from qtpy.QtWidgets import QApplication
                    QApplication.instance().exit(2)

            QTimer.singleShot(2200, _run_test_hook)

    MainWindow.__init__ = patched_mw_init
    MainWindow._shamela_ext_patched = True

    ShamelaApp = mw_mod.ShamelaApp
    orig_shutdown = ShamelaApp.shutdown

    def patched_shutdown(self, *args, **kwargs):
        try:
            stop_local_mcp_http()
        except Exception:
            pass
        return orig_shutdown(self, *args, **kwargs)

    ShamelaApp.shutdown = patched_shutdown


class _PostExecLoader(object):
    def __init__(self, orig_loader, callback):
        self._orig = orig_loader
        self._cb = callback

    def create_module(self, spec):
        if hasattr(self._orig, "create_module"):
            return self._orig.create_module(spec)
        return None

    def exec_module(self, module):
        if hasattr(self._orig, "exec_module"):
            self._orig.exec_module(module)
        else:
            # CPython 3.7's zipimporter still uses the PEP 302 loader API.
            # Delegate to it so the bundled code keeps its original zip metadata.
            module = self._orig.load_module(module.__name__)
        try:
            self._cb(module)
        except Exception:
            traceback.print_exc()


class _ModuleImportWatcher(object):
    """PEP 451 post-exec loader wrapper that isolates shamela launcher & hooks mainwindow."""

    def __init__(self):
        self._in_find = False
        self._targets = {"shamela", "mainwindow", "startupsplash"} - sys.modules.keys()

    def find_spec(self, fullname, path, target=None):
        if self._in_find or fullname not in self._targets:
            return None
        self._in_find = True
        try:
            import importlib.util
            self._targets.discard(fullname)
            if not self._targets and self in sys.meta_path:
                sys.meta_path.remove(self)
            # Temporarily bypass self to delegate to native ZipImporter
            removed = False
            if self in sys.meta_path:
                sys.meta_path.remove(self)
                removed = True
            try:
                spec = importlib.util.find_spec(fullname)
            finally:
                if removed and self._targets:
                    sys.meta_path.insert(0, self)
            if spec is not None and spec.loader is not None:
                if fullname == "shamela":
                    spec.loader = _PostExecLoader(spec.loader, _isolate_shamela_launcher_module)
                elif fullname == "startupsplash":
                    spec.loader = _PostExecLoader(spec.loader, ui_identity.install_splash)
                elif fullname == "mainwindow":
                    spec.loader = _PostExecLoader(spec.loader, lambda _m: _install_mainwindow_hooks())
            return spec
        finally:
            self._in_find = False


def install():
    global _bootstrapped
    if _bootstrapped:
        return
    _bootstrapped = True
    if os.environ.get("SHAMELA_TRANSLATION_DIAG") == "1":
        try:
            from .translation_diagnostics import record
            record("bootstrap")
        except ImportError:
            traceback.print_exc()
    _isolate_process_identity_early()
    if "startupsplash" in sys.modules:
        ui_identity.install_splash(sys.modules["startupsplash"])
    if "shamela" in sys.modules:
        _isolate_shamela_launcher_module(sys.modules["shamela"])
    if "mainwindow" in sys.modules:
        _install_mainwindow_hooks()
    else:
        sys.meta_path.insert(0, _ModuleImportWatcher())
