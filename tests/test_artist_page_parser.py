from __future__ import annotations

from my_lastfm_player.lastfm import _ArtistImageExtractor


def test_header_without_an_image_url_does_not_hide_a_later_header() -> None:
    extractor = _ArtistImageExtractor()

    extractor.feed('<div class="header-new-background-image" style="color: red"></div>')
    assert extractor.image_candidates() == (None, None, None)

    extractor.feed(
        '<div class="header-new-background-image"'
        ' style="background-image: url(https://example.invalid/a.jpg)"></div>'
    )
    assert extractor.image_candidates() == (None, None, "https://example.invalid/a.jpg")
