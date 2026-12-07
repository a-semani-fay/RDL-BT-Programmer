import pytest

from rdl_bt import cli
from rdl_bt.protocol import (
    CommandRejectedError,
    InvalidCodeError,
    Programmer,
    validate_dim_mode,
    validate_name,
    validate_pair_code,
    validate_pair_mode,
    validate_program_code,
)

from fake_unit import FakeUnit


def enter(unit, code="1234"):
    prog = Programmer(unit, idle_confirm=0.2)
    pressed = []
    info = prog.enter_programming_mode(code, on_press_button=lambda: pressed.append(1),
                                       prompt_timeout=2, button_timeout=2)
    assert pressed == [1]
    return prog, info


def test_enter_programming_mode_reports_settings():
    prog, info = enter(FakeUnit())
    assert info.firmware == "1.1"
    assert "Name RDL_BT_AA" in info.settings_text
    assert "~" not in info.settings_text


def test_bad_code_raises():
    with pytest.raises(InvalidCodeError):
        enter(FakeUnit(code="9999"))


def test_non_restarting_settings_stay_in_programming_mode():
    unit = FakeUnit()
    prog, _ = enter(unit)
    prog.set("program_code", "56781234")
    prog.set("pair_code", "4321")
    prog.set("dim", "BRIGHT")
    assert unit.settings["CC"] == "56781234"
    assert unit.settings["CP"] == "4321"
    assert unit.settings["CD"] == "BRIGHT"
    info = prog.print_settings()
    assert "Dim Mode  Bright" in info.settings_text
    assert info.firmware == "1.1"
    assert prog.in_programming_mode


def test_name_change_restarts():
    unit = FakeUnit()
    prog, _ = enter(unit)
    prog.set("name", "Conference Room 2")
    assert unit.settings["CN"] == "Conference Room 2"
    assert unit.restarted
    assert not prog.in_programming_mode


def test_reboot_sends_no_confirmation():
    unit = FakeUnit()
    prog, _ = enter(unit)
    prog.reboot()
    assert unit.restarted
    assert unit.received[-1] == "CR:REBOOT"


def test_print_sends_no_confirmation():
    unit = FakeUnit()
    prog, _ = enter(unit)
    prog.print_settings()
    prog.set("dim", "OFF")
    # A stray 'Y' after CS:PRINT would have been rejected by the unit.
    assert unit.received[1:] == ["CS:PRINT", "CD:OFF", "Y"]
    assert unit.settings["CD"] == "OFF"


@pytest.mark.parametrize("setting,value,cmd", [
    ("name", "Room 1", "CN"), ("program_code", "4321", "CC"), ("pair_code", "1111", "CP"),
    ("pair_mode", "CODE", "CM"), ("dim", "BRIGHT", "CD"),
])
def test_every_setting_answers_yes(setting, value, cmd):
    unit = FakeUnit()
    prog, _ = enter(unit)
    prog.set(setting, value)
    assert unit.received[-2:] == [f"{cmd}:{value}", "Y"]
    assert unit.settings[cmd] == value


def test_rejected_command():
    unit = FakeUnit()
    prog, _ = enter(unit)
    with pytest.raises(CommandRejectedError):
        prog.command("CD", "PURPLE")
    # Still usable afterwards.
    prog.set("dim", "OFF")
    assert unit.settings["CD"] == "OFF"


def test_real_unit_name_change_transcript():
    """Regression: the 'Yes/No' question is followed by '~#' (seen on a V1.1 unit)."""
    unit = FakeUnit()
    prog, _ = enter(unit)
    prog.set("name", "Primary Studio Bluetooth")
    assert unit.received[-2:] == ["CN:Primary Studio Bluetooth", "Y"]
    assert unit.settings["CN"] == "Primary Studio Bluetooth"


def test_unrecognised_question_followed_by_prompt():
    unit = FakeUnit(confirm_prompt="Are you sure?")
    prog, _ = enter(unit)
    prog.set("dim", "OFF")
    assert unit.settings["CD"] == "OFF"
    prog.set("pair_code", "1212")
    assert unit.settings["CP"] == "1212"


def test_unrecognised_question_without_prompt_uses_idle_fallback():
    unit = FakeUnit(confirm_prompt="Confirm save:", prompt_after_question=False)
    prog, _ = enter(unit)
    prog.set("dim", "OFF")
    assert unit.settings["CD"] == "OFF"


def test_unit_with_local_echo():
    unit = FakeUnit(echo=True)
    prog, _ = enter(unit)
    prog.set("pair_code", "1111")
    assert unit.settings["CP"] == "1111"


@pytest.mark.parametrize("fn,good,bad", [
    (validate_name, ["A", "x" * 32, "Room #1 (East)"], ["", "x" * 33, "café", "a\tb"]),
    (validate_program_code, ["1234", "12345678"], ["123", "123456789", "12a4"]),
    (validate_pair_code, ["0000"], ["000", "00000", "abcd"]),
])
def test_validators(fn, good, bad):
    for v in good:
        assert fn(v) == v
    for v in bad:
        with pytest.raises(ValueError):
            fn(v)


def test_mode_abbreviations():
    assert validate_pair_mode("s") == "SIMPLE"
    assert validate_pair_mode("code") == "CODE"
    assert validate_dim_mode("b") == "BRIGHT"
    assert validate_dim_mode("Off") == "OFF"
    with pytest.raises(ValueError):
        validate_dim_mode("dim")


# --- CLI ------------------------------------------------------------------

@pytest.fixture
def fake(monkeypatch):
    unit = FakeUnit()
    monkeypatch.setattr(cli, "_open_transport", lambda args: unit)
    return unit


def test_cli_show(fake, capsys):
    assert cli.main(["show", "-p", "X"]) == 0
    assert "Pair Mode Simple" in capsys.readouterr().out


def test_cli_set(fake, capsys):
    rc = cli.main(["set", "-p", "X", "-y", "--dim", "o", "--pair-code", "2468", "--name", "Lobby"])
    assert rc == 0
    assert fake.settings["CD"] == "OFF"
    assert fake.settings["CP"] == "2468"
    assert fake.settings["CN"] == "Lobby"
    # Name (restarting) must be sent last.
    assert fake.received[-2].startswith("CN:")


def test_cli_set_rejects_two_restarting_changes(fake):
    with pytest.raises(SystemExit) as e:
        cli.main(["set", "-p", "X", "-y", "--name", "A", "--pair-mode", "code"])
    assert "cannot be applied in one session" in str(e.value)


def test_cli_bad_code_exit_status(fake):
    assert cli.main(["show", "-p", "X", "-c", "9999"]) == 3


def test_cli_invalid_value(fake):
    with pytest.raises(SystemExit):
        cli.main(["set", "-p", "X", "-y", "--pair-code", "12"])
