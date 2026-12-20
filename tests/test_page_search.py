def test_every_page_has_the_search_box_and_dialog(admin_client):
    html = admin_client.get("/", follow_redirects=True).get_data(as_text=True)
    # page-search.js reads the sidebar's links (their .sidebar-label spans)
    # from this nav, so keep its label.
    assert 'aria-label="Main menu"' in html
    assert "data-page-search" in html and 'id="page-search"' in html and 'id="page-search-input"' in html
    assert "js/page-search.js" in html


def test_sidebar_is_the_icon_only_drawer(admin_client):
    html = admin_client.get("/", follow_redirects=True).get_data(as_text=True)
    # daisyUI's toggle (a <button>, so it can be reached with Tab) and the
    # icon-only state, styled by the is-drawer-close: variants.
    assert 'id="sidebar-toggle"' in html and "drawer-button" in html and "hamburger" not in html
    assert "is-drawer-close:w-14" in html and "is-drawer-close:tooltip" in html
