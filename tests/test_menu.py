from rdl_bt.menu import Menu, parse_settings

from fake_unit import FakeUnit

PORTS = [("COM1", "Communications Port", False), ("COM5", "Standard Serial over Bluetooth link", True)]


def run_menu(unit, keys, **kw):
    keys = list(keys)
    output = []

    def inp(prompt):
        output.append(prompt)
        if not keys:
            raise EOFError
        return keys.pop(0)

    opened = []

    def open_transport(target):
        opened.append(target)
        return unit

    menu = Menu(inp=inp, out=output.append, open_transport=open_transport,
                list_ports=lambda: PORTS, idle_confirm=0.2, prompt_timeout=2, button_timeout=2, **kw)
    assert menu.run() == 0
    return "\n".join(output), opened, keys


def test_bluetooth_port_listed_first_and_settings_shown():
    unit = FakeUnit()
    out, opened, _ = run_menu(unit, ["1", "", "q", "q"])
    assert opened == [{"port": "COM5"}]
    assert out.index("COM5") < out.index("COM1")
    assert "PRESS AND HOLD the PAIR button" in out
    assert "Name RDL_BT_AA" in out
    assert "(now: NORMAL)" in out  # current dim mode parsed from the printout


def test_change_dim_and_pair_code_then_name():
    unit = FakeUnit()
    keys = [
        "1", "",              # pick COM5, default code
        "3", "3", "y",         # dim -> BRIGHT
        "5", "12", "9876", "", # pair code: invalid first, then valid, accept default yes
        "2", "Lobby", "y",     # rename (restarts)
        "",                    # press Enter to continue
        "q",                   # quit at connection screen
    ]
    out, _, left = run_menu(unit, keys)
    assert left == []
    assert unit.settings["CD"] == "BRIGHT"
    assert unit.settings["CP"] == "9876"
    assert unit.settings["CN"] == "Lobby"
    assert "Pair code must be exactly 4 digits" in out
    assert "pair it again" in out


def test_program_code_requires_matching_confirmation():
    unit = FakeUnit()
    keys = ["1", "", "6", "55556666", "55556667",   # mismatch -> nothing changed
            "6", "55556666", "55556666", "y", "q", "q"]
    out, _, _ = run_menu(unit, keys)
    assert "do not match" in out
    assert unit.settings["CC"] == "55556666"


def test_wrong_code_shows_attempts_left_and_retry():
    unit = FakeUnit(code="2468")
    keys = ["1", "1111", "y", "2468", "q", "q"]
    out, _, _ = run_menu(unit, keys)
    assert "Attempts left before the unit restarts and un-pairs: 3" in out
    assert "Programming mode active" in out


def test_cancel_leaves_settings_unchanged():
    unit = FakeUnit()
    keys = ["1", "", "3", "c", "2", "", "q", "q"]
    run_menu(unit, keys)
    assert unit.settings["CD"] == "NORMAL"
    assert unit.settings["CN"] == "RDL_BT_AA"
    assert not unit.restarted


def test_help_screens_and_preset_port():
    unit = FakeUnit()
    out, opened, _ = run_menu(unit, ["", "i", "", "q", "h", "", "q"], port="/dev/rfcomm0")
    assert opened == [{"port": "/dev/rfcomm0"}]
    assert "FACTORY RESET" in out
    assert "HOW TO CONNECT" in out


def test_parse_settings_real_unit_format():
    text = "Name RDL_BT\nProgram Code 1234\nPair Code 0000\nPair Mode Simple\nDim Mode  Normal"
    assert parse_settings(text) == {
        "name": "RDL_BT", "program_code": "1234", "pair_code": "0000",
        "pair_mode": "SIMPLE", "dim": "NORMAL",
    }


def test_menu_rename_like_real_unit():
    unit = FakeUnit()
    out, _, _ = run_menu(unit, ["1", "", "2", "Primary Studio Bluetooth", "y", "", "q"])
    assert unit.settings["CN"] == "Primary Studio Bluetooth"
    assert unit.received[-1] == "Y"


def test_parse_settings():
    text = "Name: Room 1\nProgram Code: 1234\nPair Code = 0000\nPair Mode: CODE\nDim Mode: OFF"
    assert parse_settings(text) == {
        "name": "Room 1", "program_code": "1234", "pair_code": "0000",
        "pair_mode": "CODE", "dim": "OFF",
    }
