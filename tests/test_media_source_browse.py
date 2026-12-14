from __future__ import annotations

import pytest
from homeassistant.components import media_source
from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.abs_ha_player.http import build_browse_thumbnail_url
from tests.conftest import DEFAULT_SERVER_URL, GREG_API_KEY, SARAH_API_KEY
from tests.fake_abs import (
    FakeAbsChapter,
    FakeAbsEpisode,
    FakeAbsItem,
    FakeAbsLibrary,
    FakeAbsRouter,
    FakeAbsServer,
)
from tests.fake_speaker import FakeSpeakerHub

DOMAIN = "abs_ha_player"


async def _setup_listener(
    hass: HomeAssistant,
    *,
    enabled_libraries: list[str],
    api_key: str = GREG_API_KEY,
    user_id: str = "usr-greg",
    username: str = "greg",
) -> MockConfigEntry:
    hass.config.media_dirs = {}
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"{username} (abs.example.com)",
        unique_id=f"abs.example.com:443:{user_id}",
        data={
            "server_url": DEFAULT_SERVER_URL,
            "api_key": api_key,
            "user_id": user_id,
            "username": username,
        },
        options={"enabled_libraries": enabled_libraries, "bound_speakers": []},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_continue_listening_filters_disabled_libraries_and_ebooks(
    hass: HomeAssistant,
    fake_abs_server: FakeAbsServer,
    fake_abs_router: FakeAbsRouter,
) -> None:
    greg = fake_abs_server.users_by_key[GREG_API_KEY]
    greg.items = [
        FakeAbsItem(
            id="book-dune",
            library_id="lib-audiobooks",
            title="Dune",
            author_name="Frank Herbert",
            duration=75600.0,
            num_audio_files=12,
            in_progress=True,
            progress_last_update=3000,
        ),
        FakeAbsItem(
            id="ebook-foundation",
            library_id="lib-audiobooks",
            title="Foundation (E-Book)",
            author_name="Isaac Asimov",
            duration=0.0,
            num_audio_files=0,
            ebook_format="epub",
            in_progress=True,
            progress_last_update=4000,
        ),
        FakeAbsItem(
            id="pod-accidental",
            library_id="lib-podcasts",
            title="ATP",
            media_type="podcast",
            episodes=[
                FakeAbsEpisode(id="ep-600", title="Episode 600", published_at=1700000000000),
            ],
            in_progress=True,
            progress_last_update=2000,
            recent_episode_id="ep-600",
        ),
    ]

    entry = await _setup_listener(hass, enabled_libraries=["lib-audiobooks"])

    root = await media_source.async_browse_media(hass, f"media-source://{DOMAIN}")
    assert [child.title for child in (root.children or [])] == [
        "Continue Listening",
        "Audiobooks",
    ]

    continue_node = (root.children or [])[0]
    continue_view = await media_source.async_browse_media(hass, continue_node.media_content_id)
    children = continue_view.children or []
    assert [child.title for child in children] == ["Dune"]
    assert (
        children[0].media_content_id == f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune"
    )
    assert children[0].can_play is True
    assert children[0].can_expand is True
    assert children[0].media_class == MediaClass.ALBUM
    assert children[0].thumbnail == build_browse_thumbnail_url(entry, "book-dune")

    options_flow = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        options_flow["flow_id"],
        user_input={
            "enabled_libraries": ["lib-audiobooks", "lib-podcasts"],
            "bound_speakers": [],
        },
    )
    await hass.async_block_till_done()

    updated_continue = await media_source.async_browse_media(
        hass, f"media-source://{DOMAIN}/continue/{entry.entry_id}"
    )
    updated_children = updated_continue.children or []
    assert len(updated_children) == 2
    assert updated_children[0].media_content_id == (
        f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune"
    )
    assert updated_children[1].media_content_id == (
        f"media-source://{DOMAIN}/episode/{entry.entry_id}/pod-accidental/ep-600"
    )
    assert updated_children[1].can_play is True
    assert updated_children[1].can_expand is False
    assert updated_children[1].media_class == MediaClass.EPISODE
    assert updated_children[1].thumbnail == build_browse_thumbnail_url(entry, "pod-accidental")


async def test_audiobook_library_categories_and_in_progress_filter(
    hass: HomeAssistant,
    fake_abs_server: FakeAbsServer,
    fake_abs_router: FakeAbsRouter,
) -> None:
    greg = fake_abs_server.users_by_key[GREG_API_KEY]
    greg.items = [
        FakeAbsItem(
            id="book-dune",
            library_id="lib-audiobooks",
            title="Dune",
            author_name="Frank Herbert",
            duration=75600.0,
            num_audio_files=12,
            in_progress=True,
        ),
        FakeAbsItem(
            id="book-unstarted",
            library_id="lib-audiobooks",
            title="Hyperion",
            author_name="Dan Simmons",
            duration=60000.0,
            num_audio_files=8,
            in_progress=False,
        ),
        FakeAbsItem(
            id="ebook-in-progress",
            library_id="lib-audiobooks",
            title="Snow Crash (EPUB)",
            author_name="Neal Stephenson",
            duration=0.0,
            num_audio_files=0,
            ebook_format="epub",
            in_progress=True,
        ),
    ]

    entry = await _setup_listener(hass, enabled_libraries=["lib-audiobooks"])

    library_view = await media_source.async_browse_media(
        hass, f"media-source://{DOMAIN}/library/{entry.entry_id}/lib-audiobooks"
    )
    categories = library_view.children or []
    assert [cat.title for cat in categories] == [
        "In Progress",
        "Series",
        "Authors",
        "All Books",
    ]
    assert [cat.media_content_id for cat in categories] == [
        f"media-source://{DOMAIN}/category/{entry.entry_id}/lib-audiobooks/in_progress",
        f"media-source://{DOMAIN}/category/{entry.entry_id}/lib-audiobooks/series",
        f"media-source://{DOMAIN}/category/{entry.entry_id}/lib-audiobooks/authors",
        f"media-source://{DOMAIN}/category/{entry.entry_id}/lib-audiobooks/all_books",
    ]
    assert all(cat.can_expand and not cat.can_play for cat in categories)

    in_progress_view = await media_source.async_browse_media(hass, categories[0].media_content_id)
    books = in_progress_view.children or []
    assert [book.title for book in books] == ["Dune"]
    assert books[0].media_content_id == f"media-source://{DOMAIN}/item/{entry.entry_id}/book-dune"
    assert books[0].thumbnail == build_browse_thumbnail_url(entry, "book-dune")
    assert books[0].can_play is True
    assert books[0].can_expand is True


async def test_series_navigation_sequence_order_and_book_chapters(
    hass: HomeAssistant,
    fake_abs_server: FakeAbsServer,
    fake_abs_router: FakeAbsRouter,
) -> None:
    greg = fake_abs_server.users_by_key[GREG_API_KEY]
    greg.items = [
        FakeAbsItem(
            id="book-ex-10",
            library_id="lib-audiobooks",
            title="Leviathan Falls",
            series_id="ser-expanse",
            series_name="The Expanse",
            series_sequence="10",
            duration=70000.0,
            num_audio_files=10,
        ),
        FakeAbsItem(
            id="book-ex-1",
            library_id="lib-audiobooks",
            title="Leviathan Wakes",
            series_id="ser-expanse",
            series_name="The Expanse",
            series_sequence="1",
            duration=75000.0,
            num_audio_files=12,
            chapters=[
                FakeAbsChapter(title="Prologue", start=0.0, end=1205.0),
                FakeAbsChapter(title="Chapter 1: Miller", start=1205.0, end=3930.0),
                FakeAbsChapter(title="Chapter 2: Holden", start=3930.0, end=7200.0),
            ],
        ),
        FakeAbsItem(
            id="book-ex-2",
            library_id="lib-audiobooks",
            title="Caliban's War",
            series_id="ser-expanse",
            series_name="The Expanse",
            series_sequence="2",
            duration=72000.0,
            num_audio_files=11,
        ),
        FakeAbsItem(
            id="ebook-ex-novella",
            library_id="lib-audiobooks",
            title="Drive (EPUB)",
            series_id="ser-expanse",
            series_name="The Expanse",
            series_sequence="0.5",
            duration=0.0,
            num_audio_files=0,
            ebook_format="epub",
        ),
        FakeAbsItem(
            id="ebook-only-series-book",
            library_id="lib-audiobooks",
            title="Ebook Only Vol 1",
            series_id="ser-ebooks",
            series_name="Ebook Only Series",
            series_sequence="1",
            duration=0.0,
            num_audio_files=0,
            ebook_format="epub",
        ),
    ]

    entry = await _setup_listener(hass, enabled_libraries=["lib-audiobooks"])

    series_category = await media_source.async_browse_media(
        hass, f"media-source://{DOMAIN}/category/{entry.entry_id}/lib-audiobooks/series"
    )
    series_nodes = series_category.children or []
    assert [node.title for node in series_nodes] == ["The Expanse"]
    assert series_nodes[0].media_content_id == (
        f"media-source://{DOMAIN}/series/{entry.entry_id}/lib-audiobooks/ser-expanse"
    )
    assert series_nodes[0].thumbnail == build_browse_thumbnail_url(entry, "book-ex-1")
    assert series_nodes[0].can_play is False
    assert series_nodes[0].can_expand is True

    series_books = await media_source.async_browse_media(hass, series_nodes[0].media_content_id)
    books = series_books.children or []
    assert [book.title for book in books] == [
        "Leviathan Wakes",
        "Caliban's War",
        "Leviathan Falls",
    ]
    assert books[0].media_content_id == f"media-source://{DOMAIN}/item/{entry.entry_id}/book-ex-1"

    book_view = await media_source.async_browse_media(hass, books[0].media_content_id)
    assert book_view.title == "Leviathan Wakes"
    assert book_view.can_play is True
    assert book_view.can_expand is True
    assert book_view.thumbnail == build_browse_thumbnail_url(entry, "book-ex-1")

    chapters = book_view.children or []
    assert [ch.title for ch in chapters] == [
        "Prologue (00:00)",
        "Chapter 1: Miller (20:05)",
        "Chapter 2: Holden (1:05:30)",
    ]
    assert [ch.media_content_id for ch in chapters] == [
        f"media-source://{DOMAIN}/chapter/{entry.entry_id}/book-ex-1/0",
        f"media-source://{DOMAIN}/chapter/{entry.entry_id}/book-ex-1/1",
        f"media-source://{DOMAIN}/chapter/{entry.entry_id}/book-ex-1/2",
    ]
    assert all(ch.can_play and not ch.can_expand for ch in chapters)
    assert all(ch.media_class == MediaClass.TRACK for ch in chapters)
    assert all(ch.thumbnail == build_browse_thumbnail_url(entry, "book-ex-1") for ch in chapters)


async def test_authors_navigation_supports_authors_and_paginated_results_shapes(
    hass: HomeAssistant,
    fake_abs_server: FakeAbsServer,
    fake_abs_router: FakeAbsRouter,
) -> None:
    greg = fake_abs_server.users_by_key[GREG_API_KEY]
    greg.items = [
        FakeAbsItem(
            id="book-herbert-1",
            library_id="lib-audiobooks",
            title="Dune",
            author_id="auth-herbert",
            author_name="Frank Herbert",
            duration=75600.0,
            num_audio_files=12,
            chapters=[FakeAbsChapter(title="Book One", start=0.0, end=1800.0)],
        ),
        FakeAbsItem(
            id="ebook-herbert-2",
            library_id="lib-audiobooks",
            title="Dune Encyclopedia (EPUB)",
            author_id="auth-herbert",
            author_name="Frank Herbert",
            duration=0.0,
            num_audio_files=0,
            ebook_format="epub",
        ),
        FakeAbsItem(
            id="book-weir-1",
            library_id="lib-audiobooks",
            title="Project Hail Mary",
            author_id="auth-weir",
            author_name="Andy Weir",
            duration=58000.0,
            num_audio_files=1,
        ),
        FakeAbsItem(
            id="book-le-guin-1",
            library_id="lib-audiobooks",
            title="The Left Hand of Darkness",
            author_id="auth-leguin",
            author_name="Ursula K. Le Guin",
            duration=35000.0,
            num_audio_files=6,
        ),
    ]

    entry = await _setup_listener(hass, enabled_libraries=["lib-audiobooks"])

    authors_view = await media_source.async_browse_media(
        hass, f"media-source://{DOMAIN}/category/{entry.entry_id}/lib-audiobooks/authors"
    )
    author_nodes = authors_view.children or []
    assert [node.title for node in author_nodes] == [
        "Andy Weir",
        "Frank Herbert",
        "Ursula K. Le Guin",
    ]
    assert author_nodes[1].media_content_id == (
        f"media-source://{DOMAIN}/author/{entry.entry_id}/lib-audiobooks/auth-herbert"
    )
    assert author_nodes[1].media_class == MediaClass.ARTIST
    assert author_nodes[1].can_play is False
    assert author_nodes[1].can_expand is True

    herbert_books = await media_source.async_browse_media(hass, author_nodes[1].media_content_id)
    books = herbert_books.children or []
    assert [book.title for book in books] == ["Dune"]
    assert (
        books[0].media_content_id == f"media-source://{DOMAIN}/item/{entry.entry_id}/book-herbert-1"
    )

    book_chapters = await media_source.async_browse_media(hass, books[0].media_content_id)
    assert [ch.title for ch in (book_chapters.children or [])] == ["Book One (00:00)"]

    fake_abs_server.paginated_authors = True
    fake_abs_server.max_page_size = 2
    paginated_authors = await media_source.async_browse_media(
        hass, f"media-source://{DOMAIN}/category/{entry.entry_id}/lib-audiobooks/authors"
    )
    assert [node.title for node in (paginated_authors.children or [])] == [
        "Andy Weir",
        "Frank Herbert",
        "Ursula K. Le Guin",
    ]


async def test_all_books_az_and_non_alpha_buckets_with_pagination(
    hass: HomeAssistant,
    fake_abs_server: FakeAbsServer,
    fake_abs_router: FakeAbsRouter,
) -> None:
    greg = fake_abs_server.users_by_key[GREG_API_KEY]
    greg.items = [
        FakeAbsItem(
            id="book-1984",
            library_id="lib-audiobooks",
            title="1984",
            duration=40000.0,
            num_audio_files=5,
        ),
        FakeAbsItem(
            id="book-alert",
            library_id="lib-audiobooks",
            title="!Alert",
            duration=15000.0,
            num_audio_files=2,
        ),
        FakeAbsItem(
            id="book-artemis",
            library_id="lib-audiobooks",
            title="Artemis",
            duration=32000.0,
            num_audio_files=4,
        ),
        FakeAbsItem(
            id="book-dune",
            library_id="lib-audiobooks",
            title="Dune",
            duration=75600.0,
            num_audio_files=12,
        ),
        FakeAbsItem(
            id="book-hobbit",
            library_id="lib-audiobooks",
            title="The Hobbit",
            title_ignore_prefix="Hobbit, The",
            duration=38000.0,
            num_audio_files=6,
        ),
        FakeAbsItem(
            id="ebook-zebra",
            library_id="lib-audiobooks",
            title="Zebra (EPUB)",
            duration=0.0,
            num_audio_files=0,
            ebook_format="epub",
        ),
    ]
    fake_abs_server.max_page_size = 2

    entry = await _setup_listener(hass, enabled_libraries=["lib-audiobooks"])

    all_books_view = await media_source.async_browse_media(
        hass, f"media-source://{DOMAIN}/category/{entry.entry_id}/lib-audiobooks/all_books"
    )
    buckets = all_books_view.children or []
    assert [bucket.title for bucket in buckets] == ["A", "D", "H", "#"]
    assert [bucket.media_content_id for bucket in buckets] == [
        f"media-source://{DOMAIN}/bucket/{entry.entry_id}/lib-audiobooks/A",
        f"media-source://{DOMAIN}/bucket/{entry.entry_id}/lib-audiobooks/D",
        f"media-source://{DOMAIN}/bucket/{entry.entry_id}/lib-audiobooks/H",
        f"media-source://{DOMAIN}/bucket/{entry.entry_id}/lib-audiobooks/non_alpha",
    ]
    assert all(bucket.can_expand and not bucket.can_play for bucket in buckets)

    h_bucket = await media_source.async_browse_media(hass, buckets[2].media_content_id)
    assert [book.title for book in (h_bucket.children or [])] == ["The Hobbit"]
    assert (h_bucket.children or [])[0].thumbnail == build_browse_thumbnail_url(
        entry, "book-hobbit"
    )

    non_alpha_bucket = await media_source.async_browse_media(hass, buckets[3].media_content_id)
    assert non_alpha_bucket.title == "#"
    assert [book.title for book in (non_alpha_bucket.children or [])] == ["!Alert", "1984"]


async def test_podcast_library_shows_and_episodes_newest_first(
    hass: HomeAssistant,
    fake_abs_server: FakeAbsServer,
    fake_abs_router: FakeAbsRouter,
) -> None:
    greg = fake_abs_server.users_by_key[GREG_API_KEY]
    greg.items = [
        FakeAbsItem(
            id="pod-cortex",
            library_id="lib-podcasts",
            title="Cortex",
            media_type="podcast",
            episodes=[
                FakeAbsEpisode(id="ep-10", title="Older Episode", published_at=1700000001000),
                FakeAbsEpisode(id="ep-12", title="Newest Episode", published_at=1700000003000),
                FakeAbsEpisode(
                    id="ep-11",
                    title="Middle Episode",
                    published_at=0,
                    added_at=1700000002000,
                ),
            ],
        ),
        FakeAbsItem(
            id="pod-atp",
            library_id="lib-podcasts",
            title="Accidental Tech Podcast",
            media_type="podcast",
            episodes=[
                FakeAbsEpisode(id="ep-601", title="ATP 601", published_at=1700000005000),
            ],
        ),
    ]

    entry = await _setup_listener(hass, enabled_libraries=["lib-podcasts"])

    podcast_library = await media_source.async_browse_media(
        hass, f"media-source://{DOMAIN}/library/{entry.entry_id}/lib-podcasts"
    )
    shows = podcast_library.children or []
    assert [show.title for show in shows] == ["Accidental Tech Podcast", "Cortex"]
    assert (
        shows[1].media_content_id == f"media-source://{DOMAIN}/podcast/{entry.entry_id}/pod-cortex"
    )
    assert shows[1].media_class == MediaClass.PODCAST
    assert shows[1].can_play is False
    assert shows[1].can_expand is True
    assert shows[1].thumbnail == build_browse_thumbnail_url(entry, "pod-cortex")

    cortex_show = await media_source.async_browse_media(hass, shows[1].media_content_id)
    assert cortex_show.title == "Cortex"
    assert cortex_show.can_play is False
    assert cortex_show.can_expand is True
    assert cortex_show.thumbnail == build_browse_thumbnail_url(entry, "pod-cortex")

    episodes = cortex_show.children or []
    assert [ep.title for ep in episodes] == [
        "Newest Episode",
        "Middle Episode",
        "Older Episode",
    ]
    assert [ep.media_content_id for ep in episodes] == [
        f"media-source://{DOMAIN}/episode/{entry.entry_id}/pod-cortex/ep-12",
        f"media-source://{DOMAIN}/episode/{entry.entry_id}/pod-cortex/ep-11",
        f"media-source://{DOMAIN}/episode/{entry.entry_id}/pod-cortex/ep-10",
    ]
    assert all(ep.can_play and not ep.can_expand for ep in episodes)
    assert all(ep.media_class == MediaClass.EPISODE for ep in episodes)
    assert all(ep.thumbnail == build_browse_thumbnail_url(entry, "pod-cortex") for ep in episodes)


async def test_multi_listener_browse_trees_and_continue_listening_stay_isolated(
    hass: HomeAssistant,
    fake_abs_server: FakeAbsServer,
    fake_abs_router: FakeAbsRouter,
) -> None:
    fake_abs_server.text_plain_json = True
    greg = fake_abs_server.users_by_key[GREG_API_KEY]
    sarah = fake_abs_server.users_by_key[SARAH_API_KEY]

    greg.items = [
        FakeAbsItem(
            id="greg-book-1",
            library_id="lib-audiobooks",
            title="Greg's Book",
            duration=36000.0,
            num_audio_files=6,
            in_progress=True,
            progress_last_update=2000,
        ),
    ]
    sarah.items = [
        FakeAbsItem(
            id="sarah-book-1",
            library_id="lib-sarah-books",
            title="Sarah's Book",
            duration=42000.0,
            num_audio_files=8,
            in_progress=True,
            progress_last_update=3000,
        ),
    ]

    greg_entry = await _setup_listener(
        hass,
        enabled_libraries=["lib-audiobooks"],
        api_key=GREG_API_KEY,
        user_id="usr-greg",
        username="greg",
    )
    sarah_entry = await _setup_listener(
        hass,
        enabled_libraries=["lib-sarah-books"],
        api_key=SARAH_API_KEY,
        user_id="usr-sarah",
        username="sarah",
    )

    root = await media_source.async_browse_media(hass, f"media-source://{DOMAIN}")
    listeners = root.children or []
    assert [node.title for node in listeners] == [
        "greg (abs.example.com)",
        "sarah (abs.example.com)",
    ]

    greg_root = await media_source.async_browse_media(hass, listeners[0].media_content_id)
    assert [child.title for child in (greg_root.children or [])] == [
        "Continue Listening",
        "Audiobooks",
    ]
    greg_continue = await media_source.async_browse_media(
        hass, f"media-source://{DOMAIN}/continue/{greg_entry.entry_id}"
    )
    assert [item.title for item in (greg_continue.children or [])] == ["Greg's Book"]

    sarah_root = await media_source.async_browse_media(hass, listeners[1].media_content_id)
    assert [child.title for child in (sarah_root.children or [])] == [
        "Continue Listening",
        "Sarah's Audiobooks",
    ]
    sarah_continue = await media_source.async_browse_media(
        hass, f"media-source://{DOMAIN}/continue/{sarah_entry.entry_id}"
    )
    assert [item.title for item in (sarah_continue.children or [])] == ["Sarah's Book"]


async def test_browse_rejects_disabled_libraries_ebooks_and_invalid_identifiers(
    hass: HomeAssistant,
    fake_abs_server: FakeAbsServer,
    fake_abs_router: FakeAbsRouter,
) -> None:
    greg = fake_abs_server.users_by_key[GREG_API_KEY]
    greg.items = [
        FakeAbsItem(
            id="ebook-1",
            library_id="lib-audiobooks",
            title="Plain Ebook",
            duration=0.0,
            num_audio_files=0,
            ebook_format="epub",
        ),
        FakeAbsItem(
            id="pod-disabled",
            library_id="lib-podcasts",
            title="Disabled Podcast",
            media_type="podcast",
        ),
    ]

    entry = await _setup_listener(hass, enabled_libraries=["lib-audiobooks"])

    with pytest.raises(BrowseError):
        await media_source.async_browse_media(
            hass, f"media-source://{DOMAIN}/library/{entry.entry_id}/lib-podcasts"
        )

    with pytest.raises(BrowseError):
        await media_source.async_browse_media(
            hass, f"media-source://{DOMAIN}/item/{entry.entry_id}/ebook-1"
        )

    with pytest.raises(BrowseError):
        await media_source.async_browse_media(
            hass, f"media-source://{DOMAIN}/podcast/{entry.entry_id}/pod-disabled"
        )

    with pytest.raises(BrowseError):
        await media_source.async_browse_media(
            hass, f"media-source://{DOMAIN}/category/{entry.entry_id}/lib-audiobooks/unknown"
        )

    with pytest.raises(BrowseError):
        await media_source.async_browse_media(
            hass, f"media-source://{DOMAIN}/bucket/{entry.entry_id}/lib-audiobooks/1"
        )

    with pytest.raises(BrowseError):
        await media_source.async_browse_media(
            hass, f"media-source://{DOMAIN}/series/{entry.entry_id}/lib-audiobooks/missing-series"
        )

    fake_abs_server.status_overrides["/api/me/items-in-progress"] = 500
    with pytest.raises(BrowseError):
        await media_source.async_browse_media(
            hass, f"media-source://{DOMAIN}/continue/{entry.entry_id}"
        )


@pytest.mark.parametrize("auth_status", [401, 403])
@pytest.mark.parametrize(
    "path_template",
    [
        "continue/{entry_id}",
        "category/{entry_id}/lib-audiobooks/in_progress",
        "item/{entry_id}/book-dune",
        "library/{entry_id}/lib-podcasts",
    ],
)
async def test_browse_auth_error_triggers_reauth(
    hass: HomeAssistant,
    fake_abs_server: FakeAbsServer,
    fake_abs_router: FakeAbsRouter,
    auth_status: int,
    path_template: str,
) -> None:
    entry = await _setup_listener(hass, enabled_libraries=["lib-audiobooks", "lib-podcasts"])
    fake_abs_server.auth_error_status = auth_status
    fake_abs_server.revoke_key(GREG_API_KEY)

    identifier = path_template.format(entry_id=entry.entry_id)
    with pytest.raises(BrowseError):
        await media_source.async_browse_media(hass, f"media-source://{DOMAIN}/{identifier}")
    await hass.async_block_till_done()

    reauth_flows = [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == SOURCE_REAUTH
    ]
    assert len(reauth_flows) == 1


async def test_series_fallback_preserves_sequence_order(
    hass: HomeAssistant,
    fake_abs_server: FakeAbsServer,
    fake_abs_router: FakeAbsRouter,
) -> None:
    fake_abs_server.omit_series_books = True
    greg = fake_abs_server.users_by_key[GREG_API_KEY]
    greg.items = [
        FakeAbsItem(
            id="book-ex-10",
            library_id="lib-audiobooks",
            title="Leviathan Falls",
            series_id="ser-expanse",
            series_name="The Expanse",
            series_sequence="10",
            duration=70000.0,
            num_audio_files=10,
        ),
        FakeAbsItem(
            id="book-ex-2",
            library_id="lib-audiobooks",
            title="Caliban's War",
            series_id="ser-expanse",
            series_name="The Expanse",
            series_sequence="2",
            duration=72000.0,
            num_audio_files=11,
        ),
        FakeAbsItem(
            id="book-ex-1",
            library_id="lib-audiobooks",
            title="Leviathan Wakes",
            series_id="ser-expanse",
            series_name="The Expanse",
            series_sequence="1",
            duration=75000.0,
            num_audio_files=12,
        ),
    ]

    entry = await _setup_listener(hass, enabled_libraries=["lib-audiobooks"])

    series_books = await media_source.async_browse_media(
        hass, f"media-source://{DOMAIN}/series/{entry.entry_id}/lib-audiobooks/ser-expanse"
    )
    books = series_books.children or []
    assert [book.title for book in books] == [
        "Leviathan Wakes",
        "Caliban's War",
        "Leviathan Falls",
    ]
    item_requests = [
        req
        for req in fake_abs_server.requests
        if req.method == "GET" and req.url.path == "/api/libraries/lib-audiobooks/items"
    ]
    assert len(item_requests) == 1
    assert item_requests[0].url.query.get("sort") == "sequence"


async def test_browse_cover_proxy_serves_http_lan_covers_and_enforces_auth(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    hass_client_no_auth: ClientSessionGenerator,
    fake_abs_router: FakeAbsRouter,
) -> None:
    lan_server = FakeAbsServer("http://172.22.22.5:13378")
    lan_user = lan_server.add_user(
        user_id="usr-greg",
        username="greg",
        api_key=GREG_API_KEY,
        libraries=[FakeAbsLibrary(id="lib-audiobooks", name="Audiobooks")],
    )
    lan_user.items = [
        FakeAbsItem(
            id="book-lan-cover",
            library_id="lib-audiobooks",
            title="Dungeon Crawler Carl",
            author_name="Matt Dinniman",
            duration=48000.0,
            num_audio_files=1,
            in_progress=True,
        ),
    ]
    lan_server.cover_content_types["book-lan-cover"] = "image/webp; charset=utf-8"
    fake_abs_router.register(lan_server)

    hass.config.media_dirs = {}
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="greg (172.22.22.5)",
        unique_id="172.22.22.5:13378:usr-greg",
        data={
            "server_url": "http://172.22.22.5:13378",
            "api_key": GREG_API_KEY,
            "user_id": "usr-greg",
            "username": "greg",
        },
        options={"enabled_libraries": ["lib-audiobooks"], "bound_speakers": []},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    continue_view = await media_source.async_browse_media(
        hass, f"media-source://{DOMAIN}/continue/{entry.entry_id}"
    )
    book_node = (continue_view.children or [])[0]
    assert book_node.thumbnail is not None
    assert book_node.thumbnail.startswith(
        f"/api/abs_ha_player/cover/{entry.entry_id}/book-lan-cover?token="
    )
    assert "http://172.22.22.5:13378" not in book_node.thumbnail

    authed_client = await hass_client()
    unauthed_client = await hass_client_no_auth()

    authed_resp = await authed_client.get(
        f"/api/abs_ha_player/cover/{entry.entry_id}/book-lan-cover"
    )
    assert authed_resp.status == 200
    assert authed_resp.headers["Content-Type"] == "image/webp"
    assert authed_resp.headers["Cache-Control"] == "private, max-age=3600"
    assert await authed_resp.read() == b"COVER:book-lan-cover"

    token_resp = await unauthed_client.get(book_node.thumbnail)
    assert token_resp.status == 200
    assert token_resp.headers["Content-Type"] == "image/webp"
    assert await token_resp.read() == b"COVER:book-lan-cover"

    missing_token_resp = await unauthed_client.get(
        f"/api/abs_ha_player/cover/{entry.entry_id}/book-lan-cover"
    )
    assert missing_token_resp.status == 403

    bad_token_resp = await unauthed_client.get(
        f"/api/abs_ha_player/cover/{entry.entry_id}/book-lan-cover?token=wrong"
    )
    assert bad_token_resp.status == 403

    bad_bearer_resp = await unauthed_client.get(
        f"/api/abs_ha_player/cover/{entry.entry_id}/book-lan-cover",
        headers={"Authorization": "Bearer invalid-ha-token"},
    )
    assert bad_bearer_resp.status == 401

    unknown_entry_unauthed = await unauthed_client.get(
        "/api/abs_ha_player/cover/nonexistent-entry/book-lan-cover"
    )
    assert unknown_entry_unauthed.status == 403

    unknown_entry_authed = await authed_client.get(
        "/api/abs_ha_player/cover/nonexistent-entry/book-lan-cover"
    )
    assert unknown_entry_authed.status == 404

    missing_item_resp = await authed_client.get(
        f"/api/abs_ha_player/cover/{entry.entry_id}/does-not-exist"
    )
    assert missing_item_resp.status == 404

    hub = FakeSpeakerHub(hass)
    hub.add_speaker("media_player.study_show_8", friendly_name="Study Show 8")
    resolved = await media_source.async_resolve_media(
        hass, book_node.media_content_id, "media_player.study_show_8"
    )
    assert resolved.url.startswith("http://172.22.22.5:13378/public/session/")

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    unloaded_resp = await unauthed_client.get(book_node.thumbnail)
    assert unloaded_resp.status == 403
