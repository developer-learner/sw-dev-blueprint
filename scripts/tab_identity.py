"""tab_identity — the browser tab shows the app's own name and icon (D-315).

A frozen browser test opens a page and calls `check_tab(page, "App Name")`. The
freeze installs this file as tests/tab_identity.py; change it only in the builder.
The icon is loaded by the browser itself, from the address the page gives.
"""

READ_TAB = """async () => {
  const load = url => new Promise(done => {
    const image = new Image();
    setTimeout(() => done(false), 10000);
    image.onload = () => image.decode().then(() => done(true), () => done(false));
    image.onerror = () => done(false);
    image.src = url;
  });
  const icons = [];
  for (const link of document.querySelectorAll('link[rel~="icon" i]')) {
    const address = link.getAttribute("href") || "";
    icons.push({address: address.slice(0, 80), loads: Boolean(address) && await load(link.href)});
  }
  return {title: document.title, icons};
}"""


def check_tab(page, app_name: str) -> None:
    """Fail unless the open page's title starts with app_name and its icon is a real image."""
    assert app_name.strip(), "check_tab needs the app's name"
    tab = page.evaluate(READ_TAB)
    assert tab["title"].startswith(app_name), \
        f"the page's <title> must start with {app_name!r}, it is {tab['title']!r}"
    assert tab["icons"], 'the page has no <link rel="icon"> in its <head>'
    broken = [icon["address"] for icon in tab["icons"] if not icon["loads"]]
    assert not broken, f"the tab icon does not load as an image: {broken}"
