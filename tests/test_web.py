"""Serving the web app so a phone never mixes files from two versions."""

import re


def test_the_page_links_its_files_by_content_and_nothing_is_kept_unchecked(client):
    page = client.get("/list")
    links = re.findall(r'"(/static/(?:styles\.css|app\.js)\?v=[0-9a-f]{12})"', page.text)
    assert len(links) == 2
    for path in (*links, "/", "/list", "/sw.js", "/manifest.webmanifest", "/static/icon.svg"):
        r = client.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache", path
    again = client.get(links[0], headers={"if-none-match": client.get(links[0]).headers["etag"]})
    assert again.status_code == 304 and again.headers["cache-control"] == "no-cache"
    assert client.get("/api/nope").status_code == 404
