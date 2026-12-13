"""Protocol parsing tests. Pure functions, no Home Assistant needed."""

from rcp import parse_line


def test_ok_get_number():
    m = parse_line("OK get MIXER:Current/InCh/Fader/On 39 0 1")
    assert (m.kind, m.cmd, m.x, m.y, m.value, m.display) == ("OK", "get", 39, 0, 1, None)


def test_ok_set_carries_display():
    m = parse_line('OK set MIXER:Current/InCh/Fader/On 39 0 0 "OFF"')
    assert m.kind == "OK"
    assert m.value == 0
    assert m.display == "OFF"


def test_clamped_reply_is_still_ok():
    m = parse_line('OKm set MIXER:Current/InCh/Fader/Level 39 0 -32768 "-?"')
    assert m.kind == "OKm"
    assert m.ok
    assert m.value == -32768


def test_notify_from_another_client():
    m = parse_line('NOTIFY set MIXER:Current/Mix/Fader/Level 7 0 -75 "-0.75"')
    assert (m.kind, m.cmd, m.x, m.y, m.value) == ("NOTIFY", "set", 7, 0, -75)
    assert m.display == "-0.75"


def test_named_string_param_has_no_number():
    m = parse_line('OK get MIXER:Current/InCh/Label/Name 0 0 "Lapel"')
    assert m.value is None
    assert m.display == "Lapel"
    assert m.param.endswith("/Name")


def test_error_line():
    m = parse_line("ERROR get WrongFormat")
    assert m.kind == "ERROR"
    assert not m.ok


def test_devinfo():
    m = parse_line('OK devinfo version "V4.01"')
    assert (m.kind, m.cmd, m.display) == ("OK", "devinfo", "V4.01")


def test_blank_and_garbage():
    assert parse_line("") is None
    assert parse_line("   ") is None
    assert parse_line("total nonsense here") is None
