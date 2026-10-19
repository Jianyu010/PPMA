"""The host's zone is the user's until the PPMA app reports one (#668)."""

from pathlib import Path

from ppma.bootstrap.host_zone import host_zone


def test_tz_wins(tmp_path: Path) -> None:
    assert host_zone(environ={"TZ": "Asia/Shanghai"}, localtime=tmp_path / "none") == (
        "Asia/Shanghai"
    )
    assert host_zone(environ={"TZ": ":Europe/Paris"}, localtime=tmp_path / "none") == (
        "Europe/Paris"
    )


def test_the_localtime_link_names_the_zone(tmp_path: Path) -> None:
    target = tmp_path / "zoneinfo" / "Asia" / "Shanghai"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"TZif")
    link = tmp_path / "localtime"
    link.symlink_to(target)
    assert host_zone(environ={"TZ": "not a zone"}, localtime=link) == "Asia/Shanghai"


def test_nothing_readable_is_utc(tmp_path: Path) -> None:
    assert host_zone(environ={}, localtime=tmp_path / "missing") == "UTC"
