# RDL-BT-Programmer

A cross-platform (Windows, macOS, Linux) command-line tool for programming
RDL (Radio Design Labs) Bluetooth units. It automates the serial-terminal
procedure in
[`Instructions-for-Bluetooth-Programming(1).pdf`](Instructions-for-Bluetooth-Programming(1).pdf):
it waits for the `~` prompt, sends the program code, tells you when to press
the PAIR button, sends the `CN` / `CC` / `CP` / `CM` / `CD` / `CS` / `CR`
commands, and answers the `Yes/No` confirmation questions for you.

## Install

You need Python 3.8 or newer:

```bash
pip install git+https://github.com/a-semani-fay/RDL-BT-Programmer
```

or from a checkout:

```bash
pip install .
```

You can also skip Python. Every CI run builds standalone `rdl-bt` executables
for Windows, macOS and Linux. Download them from the run's **Artifacts** on
the repository's *Actions* tab.

## Connecting to a unit

1. **Pair** the RDL unit with the computer in the system Bluetooth settings.
2. **Find the Bluetooth serial port** the OS created for it:

   | OS      | Port                                                                                   |
   |---------|----------------------------------------------------------------------------------------|
   | Windows | *Settings → Bluetooth → More Bluetooth settings → COM Ports*. Use the **Outgoing** port, e.g. `COM5` |
   | macOS   | `/dev/cu.<unit name>`, e.g. `/dev/cu.RDL_BT_xx`                                         |
   | Linux   | `sudo rfcomm bind 0 <MAC> 1` → `/dev/rfcomm0`, or skip the port and pass `--address <MAC>` |

   `rdl-bt ports` lists the serial ports on the computer and marks the Bluetooth ones.

3. Run a command with `--port` (or `--address` on Linux/Windows). After the
   program code is sent, the tool prompts you to **press and hold the PAIR
   button for 1 second**, as the RDL procedure requires.

## Guided menu (easiest)

Run `rdl-bt` with no arguments (or `rdl-bt menu`), or double-click the
standalone executable. A step-by-step menu then guides you:

1. **Pick the unit's port** from a numbered list. Bluetooth ports are listed
   first. `[h]` explains how to pair a unit and find its port.
2. **Enter the program code.** Press Enter to use the factory code 1234. The
   menu then tells you when to press the PAIR button. A wrong code shows how
   many attempts are left before the unit resets its pairing.
3. **Choose what to change** from the main menu. It shows each setting's
   current value, explains every choice, checks your input, and asks before
   saving.

```
----------------------------------------------------------------
 MAIN MENU  (unit is in programming mode)
----------------------------------------------------------------
  [1] View current settings
  [2] Change product name        (now: RDL_BT_AA)  (unit restarts)
  [3] Change LED dim mode        (now: NORMAL)
  [4] Change pair mode           (now: SIMPLE)  (unit restarts)
  [5] Change pair code           (now: 0000)
  [6] Change program code        (now: 1234)
  [7] Reboot the unit (keeps settings, ends session)
  [i] What does each setting do? / Factory reset
  [q] Disconnect
```

The menu also guards against common mistakes:

- A new program code must be typed twice.
- It warns before any change that restarts and un-pairs the unit.
- `[i]` shows a summary of every setting and the factory-reset steps, so you
  don't need the PDF.

You can skip the port list with `rdl-bt menu --port COM5`.

## Command-line usage

These commands suit scripts, or repeating the same setup on many units.

```bash
# Show current settings (factory program code 1234 is the default)
rdl-bt show --port COM5

# Change settings; the tool asks for confirmation first (-y skips the question)
rdl-bt set --port /dev/cu.RDL_BT_xx --name "Conference Room 2" --dim normal

# Change program code, pair code and pair mode in one go
rdl-bt set -p COM5 --new-code 24681357 --pair-code 4321 --pair-mode code

# Use a non-default current program code
rdl-bt show -p COM5 --code 24681357        # or set RDL_BT_CODE=24681357

# Reboot the unit (leaves programming mode, settings unchanged)
rdl-bt reboot -p COM5

# Manual fallback: a plain interactive serial terminal
rdl-bt terminal -p COM5
```

| Option          | Unit command | Allowed values                                    | After saving               |
|-----------------|-------------|---------------------------------------------------|----------------------------|
| `--name`        | `CN`        | 1–32 printable characters                         | unit restarts and un-pairs |
| `--new-code`    | `CC`        | 4–8 digits                                        | stays in programming mode  |
| `--pair-code`   | `CP`        | exactly 4 digits (used only in `CODE` pair mode)  | stays in programming mode  |
| `--pair-mode`   | `CM`        | `SIMPLE`, `CODE` (or `S`, `C`)                     | unit restarts and un-pairs |
| `--dim`         | `CD`        | `OFF`, `NORMAL`, `BRIGHT` (or `O`, `N`, `B`)        | stays in programming mode  |

Settings that keep the unit in programming mode go first. `--name` or
`--pair-mode` goes last. Both of those restart and un-pair the unit, so you
can't change both in one run: change one, "forget" and re-pair the unit, then
run `rdl-bt set` again for the other.

Other options:

- `-v` / `--verbose` echoes everything the unit sends.
- `--eol {crlf,cr,lf,none}` sets the line ending sent after each entry.
- `--timeout` and `--button-timeout` set how long the tool waits for the `~` prompt and for the PAIR button press.

Exit codes:

| Code | Meaning                          |
|------|----------------------------------|
| 0    | Success                          |
| 1    | Aborted at the confirmation      |
| 3    | Program code rejected            |
| 4    | Command rejected                 |
| 5    | Communication error or timeout   |

> ⚠️ After **four** invalid program codes the unit restarts and un-pairs.
> The tool never retries a rejected code automatically. If the program code
> is lost, do the factory reset described in the PDF: power-cycle the unit,
> then hold the recessed reset button until the green LED flashes.

## Factory defaults

| Setting      | Default     |
|--------------|-------------|
| Product name | `RDL_BT_**` |
| Program code | `1234`      |
| Pair code    | `0000`      |
| Pair mode    | `SIMPLE`    |
| Dim mode     | `NORMAL`    |

## Development

```bash
pip install -e ".[test]"
pytest
```

The tests run against a simulated unit (`tests/fake_unit.py`) that follows the
documented protocol.
