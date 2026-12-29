def rename_items(title_by_action: dict[str, str]):
    """
    Rename the items of the first menu: {'terminate:': 'Quit ABS'}.
    """
    from AppKit import NSApp

    for item in NSApp.mainMenu().itemAtIndex_(0).submenu().itemArray():
        if item.action() in title_by_action:
            item.setTitle_(title_by_action[item.action()])


def set_menu_titles(title_by_action: dict[str, str]):
    """
    Give the macOS menu its titles in the process of the app window.
    """
    import webview
    from PyObjCTools import AppHelper

    # pywebview makes the menu right after this event, in the thread that takes the call.
    if webview.windows[0].events.shown.wait(timeout=60):
        AppHelper.callAfter(rename_items, title_by_action)
