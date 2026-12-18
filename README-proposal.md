# Richer device files

Every field below is **optional and new**. OpenMIDI's own fields (`brand`, `device_name`,
`midi_in`, `midi_thru`, `midi_clock`, `phantom_power`, `midi_channel`, `pc`, `cc` with
`name`, `value`, `min`, `max`, `type`, `description`, ...) stay exactly as they are, so
every existing file is still valid, the site and app keep working, and a file can be
upgraded one control at a time. The new fields say as data what descriptions say in
words: what a control does, how its values work, how presets are numbered, what the
device sends back, the SysEx it speaks, and where each fact came from.

Examples, each upgraded in place or added:

- `data/brands/line6/helixfloor.yaml`: roles throughout, snapshots as a choice, programs,
  what it sends;
- `data/brands/strymon/timelinemx.yaml`: real units, choices, momentary switches, notes,
  banked programs;
- `data/brands/fractalaudiosystems/axe-fx3.yaml` (new): an assignable device with a
  suggested mapping, and a protocol;
- `data/protocols/fractal_third_party.yaml`: Fractal's third-party SysEx.

## Checking a file

```sh
pip install pyyaml jsonschema
python3 tools/validate.py                               # everything in data/
python3 tools/validate.py data/brands/line6/helixfloor.yaml
```

`schema/device.schema.json` and `schema/protocol.schema.json` (JSON Schema 2020-12) check
the structure; `tools/validate.py` runs them and checks what a schema can't: roles against
`schema/roles.yaml`, sources and protocols that resolve, values that match their kind,
`part_of` links, the files `mapping.json` names. All 610 existing files pass unchanged.

**YAML traps.** YAML reads `on`, `off`, `yes` and `no` as true and false: quote them as
names (`name: 'On'`), never use them as keys. Quote dates (`read: '2026-12-18'`): a bare
date doesn't become JSON. The validator catches both.

## The device

**`covers`:** the models a file describes, when several share one file. Each model's entry
in `mapping.json` names the file with `file` (a model without it still uses its own
`value`, as today; `compile_yaml.py` and `validate_brand_yaml.py` would read `file` too,
a line each):

```yaml
covers: [helix, helixfloor, helixlt]        # data/brands/line6/helix.yaml
```
```json
{"name": "Helix LT", "value": "helixlt", "file": "helix"}
```

**`firmware`:** the firmware the file is for, as a version range.

```yaml
firmware: '>=1.18'
```

**`device_type`:** OpenMIDI's values, plus `amp`, `looper`, `plugin` and `app`.
**`midi_inputs` / `midi_outputs`:** OpenMIDI's port lists, plus the types `ble`,
`trs_type_b_3.5mm` and `trs_type_b_6.35mm`.

**`channel`:** its default, whether it can listen on every channel, whether it can be set.

```yaml
channel: {default: 1, omni: true, settable: true}
```

## Controls

Each `cc` entry (and each entry of `nrpn`, `notes` and `sysex`) may add:

**`label`:** a short name for small screens, up to 8 characters. **`role`** and
**`slot`:** what the control does, from `schema/roles.yaml` (a growing list: add a role by
pull request), and which one when there are several. A role says what, not how: a tuner
switched by any value and one with an off/on pair are both `tuner`.

```yaml
- {name: Emulates FS1, value: 49, ..., label: FS1, role: footswitch, slot: FS1}
```

**`kind`**, with the values that go with it (`type` stays as it is; `kind` says more):

```yaml
kind: toggle                      # on_value, off_value; on_from: values from it up read as on
off_value: 0
on_value: 127
on_from: 64
```
```yaml
kind: momentary                   # press, release
press: 0
release: 127
```
```yaml
kind: trigger                     # send, or any_value: true (anything in min..max)
any_value: true
```
```yaml
kind: range                       # min..max as ever; unit and points in real values
unit: dB
points: [[0, -3], [30, 0], [60, 3]]
```
```yaml
kind: choice                      # each value, or from..to, with its name
choices:
  - {value: 0, name: Snapshot 1}
  - {value: 8, name: Next snapshot, role: scene_up}
  - {from: 64, to: 127, name: Page right, role: page_next}
```

**`channel`:** for gear listening on several channels, a fixed channel or an offset from its
base channel (`channel: 3`, `channel: {offset: 2}`). **`lsb`:** this CC is the coarse half of
a 14-bit pair (`lsb: 39`).

**`part_of`:** OpenMIDI often lists one entry per value (`Snapshot 1` ... `Snapshot 8`,
all CC 69). Keep them, add one entry for the whole control, and point them at it; a reader of
kinds uses that one:

```yaml
- {name: Snapshot 1, value: 69, min: 0, max: 0, type: variable, description: '', part_of: Snapshot}
```

**`suggested: true`:** not a default but a proposed assignment, for assignable gear (below).

**`source`, `confidence`, `note`:** where the fact came from (an id from `sources`; the first
source when left out), how sure (`high`, `medium`, `low`; by default from the source's kind)
and why, in a few words.

```yaml
- {name: Looper Redo, value: '90', ..., source: openmidi_contrib, confidence: low,
   note: The manual gives CC 99; see the entry added below.}
```

## Other messages

**`nrpn`:** parameters by NRPN, with `number` (or `msb` and `lsb`), `min`, `max` and
`value_bits` (7 or 14).

```yaml
nrpn:
  - {name: Cutoff, number: 1280, min: 0, max: 16383, value_bits: 14, kind: range}
```

**`notes`:** controls played by notes (pads, a looper's note map): `number`, and the
velocities that do it as `min`..`max`.

```yaml
notes:
  - {name: Looper Record, number: 0, min: 1, max: 127, role: looper_record, kind: trigger, any_value: true}
```

**`sysex`:** one-off SysEx messages as templates: two hex digits per byte, `{field}` for
what varies.

```yaml
sysex:
  - name: Preset mode
    template: F0 00 01 74 14 12 48 4B F7
    role: view
```

## Presets

**`programs`:** how many, how the device numbers them, and the bank select that reaches
past 128. `meaning: more_presets` continues the numbering (bank * size + PC);
`meaning: setlist` chooses a set of its own. `named` lists programs with names of their own
(an amp's channels) or a fixed program change.

```yaml
programs:
  count: 128
  first_pc: 0
  numbering: {banks: 32, per_bank: 4, label: '{bank:02}{slot:A}'}    # 01A ... 32D
  bank_select: {cc: 32, meaning: setlist}
```

Scenes and snapshots are controls with the `scene_select` role.

## Assignable gear

**`assignable`:** the device has no fixed CCs: they're assigned on it. Entries marked
`suggested: true` are a mapping to set up there. The device's documentation is the source
of how to assign, not of the suggested numbers, which name their own source.

```yaml
assignable:
  setting: Setup > MIDI/Remote
  note: Each function takes a CC number, a pedal or switch, or None.
```

## What it sends

**`sends`:** what the device sends by itself, when, and the setting that turns it on.

```yaml
sends:
  - {message: program_change, when: preset_change, setting: Global Settings > MIDI/Tempo > MIDI PC Send}
  - {message: {cc: 69}, when: scene_change, setting: Snapshot CC Send, default: false}
  - {message: {protocol: fractal_third_party, id: tuner_data}, when: tuner}
```

## Protocols

**`protocols`:** a protocol in `data/protocols/`, named with `ref`, given its `params`,
with the features this device has (`supports`) and the setting it needs. A protocol only
one device speaks can be written `inline` instead.

```yaml
protocols:
  - ref: fractal_third_party
    params: {model: 0x10}
    supports: [bypass, scene, preset_name, scene_name, tuner, tempo]
    setting: Setup > MIDI/Remote > General > Send Realtime Sysex
```

A protocol file (`schema/protocol.schema.json`) lists its `params`, its `checksum`, shared
`tables` of values, and its `messages`, each a template with named fields:

```yaml
- id: tuner_data
  name: A tuner reading
  feature: tuner
  direction: from_device
  template: F0 00 01 74 {model} 11 {note} {string} {cents} F7
  checksum: false
  fields:
    note: {min: 0, max: 11}
    string: {min: 0, max: 5}
    cents: {encoding: offset_binary, offset: 63, unit: cents}
```

Identical models share a file through `mapping.json` (`covers`, above). There's no
`extends`: near-identical models keep a file each.

## Provenance

**`quirks`:** short statements a controller has to know, each a string or
`{text, source, confidence}`.

```yaml
quirks:
  - A CC 69 received while a preset loads waits until the load ends.
```

**`sources`:** every source used: `id`, `kind` (`official`, `mirror`, `community`, `forum`,
`capture`, `inferred`), `title`, `url`, the document's `version`, when it was `read`.

```yaml
sources:
  - id: manual
    kind: official
    title: TimeLine MX User Manual, MIDI CC Reference
    url: https://www.strymon.net/manuals/TimeLineMX_UserManual_RevA.pdf
    version: Rev A, for firmware 1.18 and later
    read: '2026-12-18'
```

Adding `sources` to an existing file makes its first source the source of every entry
that doesn't name one: name the earlier contribution as a source of its own for the
entries you haven't checked.

**`tested`:** who checked it on the device, with which firmware, when.

```yaml
tested:
  - {by: a GitHub username, firmware: '3.80', date: '2026-12-20', what: snapshots and the looper}
```

**`generated`:** whether a person or an agent wrote the file, and who reviewed it.

```yaml
generated: {by: agent, reviewed: false}
```
