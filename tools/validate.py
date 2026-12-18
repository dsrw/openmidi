#!/usr/bin/env python3
"""Validate OpenMIDI device and protocol files against the schema, and what a schema can't check.

    python3 tools/validate.py                 every file in data/ and mapping.json
    python3 tools/validate.py PATH ...        those files, or every .yaml under those folders

Run from the repository's root (the folder holding schema/ and data/), or pass --root.
Needs PyYAML and jsonschema (pip install pyyaml jsonschema).

Beyond the JSON Schema (schema/device.schema.json, schema/protocol.schema.json) it checks:
roles against schema/roles.yaml and their slots; that every source a fact names is one
of the file's sources; that protocol refs resolve, with their params and features; that
values match their kind (a toggle's values within min..max, choices not overlapping, a
range's points in order); part_of links; program labels; sysex templates' fields; the
files mapping.json names, including several models sharing one file; and that the file
becomes JSON as data/all.json needs (a date or a YAML boolean key doesn't).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml
import jsonschema

KNOWN_DEVICE_TYPES = {
    "effect", "guitar_processor", "midi_controller", "drum_machine", "synth", "midi_router",
    "daw_control_surface", "others", "amp", "looper", "plugin", "app",
}
KNOWN_PORT_TYPES = {
    "5pin", "trs_type_a_3.5mm", "trs_type_b_3.5mm", "trs_type_a_6.35mm", "trs_type_b_6.35mm",
    "tip_active_3.5mm", "usb_device", "usb_host", "ble", "unknown",
}
LEGACY_KEYS = {"data", "name", "description", "midi-thru"}
KIND_FIELDS = {
    "toggle": {"on_value", "off_value", "on_from"},
    "momentary": {"press", "release"},
    "trigger": {"send", "any_value"},
    "range": {"unit", "points"},
    "choice": {"choices"},
}
ALL_KIND_FIELDS = set().union(*KIND_FIELDS.values())
CONTROL_LISTS = ("cc", "nrpn", "notes", "sysex")
FIRMWARE_RANGE = re.compile(r"^\s*(?:(?:[<>]=?|=)?\s*v?\d+(?:\.\d+)*[a-z]?\s*)+$", re.I)
LABEL_FIELD = re.compile(r"\{([a-z]+)(?::([^}]*))?\}")
TEMPLATE_TOKEN = re.compile(r"^(?:[0-9A-F]{2}|\{([a-z0-9_]+)\})$")


class Issues:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def error(self, where: str, message: str) -> None:
        self.errors.append(f"{where}: {message}")

    def warn(self, where: str, message: str) -> None:
        self.warnings.append(f"{where}: {message}")


def to_int(value: object) -> int | None:
    """OpenMIDI's numbers: an int, or a numeric string; None for anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def non_string_keys(node: object, path: str = "") -> list[str]:
    found = []
    if isinstance(node, dict):
        for key, value in node.items():
            if not isinstance(key, str):
                found.append(f"{path}/{key!r}")
            found += non_string_keys(value, f"{path}/{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found += non_string_keys(value, f"{path}[{index}]")
    return found


class Validator:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.issues = Issues()
        schema_dir = root / "schema"
        self.device_schema = json.loads((schema_dir / "device.schema.json").read_text())
        self.protocol_schema = json.loads((schema_dir / "protocol.schema.json").read_text())
        roles_doc = yaml.safe_load((schema_dir / "roles.yaml").read_text())
        self.roles: dict = roles_doc["roles"]
        self.device_validator, self.protocol_validator = self.make_validators()
        self.protocols: dict[str, dict | None] = {}
        self.mapping_files: dict[str, set[str]] | None = None  # "brand/file" -> models

    # -- schema -------------------------------------------------------------------------

    def make_validators(self):
        cls = jsonschema.Draft202012Validator
        try:
            from referencing import Registry, Resource
            registry = Registry().with_resources([
                (self.device_schema["$id"], Resource.from_contents(self.device_schema)),
                (self.protocol_schema["$id"], Resource.from_contents(self.protocol_schema)),
            ])
            return (cls(self.device_schema, registry=registry),
                    cls(self.protocol_schema, registry=registry))
        except ImportError:  # jsonschema before 4.18
            store = {self.device_schema["$id"]: self.device_schema,
                     self.protocol_schema["$id"]: self.protocol_schema}
            make = lambda schema: cls(schema, resolver=jsonschema.RefResolver.from_schema(schema, store=store))
            return make(self.device_schema), make(self.protocol_schema)

    def schema_errors(self, where: str, doc: dict, validator) -> bool:
        errors = sorted(validator.iter_errors(doc), key=lambda e: list(e.absolute_path))
        for error in errors:
            # Report the deepest, most specific cause of an anyOf / oneOf failure.
            while error.context:
                error = min(error.context, key=lambda e: len(list(e.relative_path)) * -1)
            location = "/".join(str(p) for p in error.absolute_path) or "(top)"
            self.issues.error(where, f"{location}: {error.message}")
        return bool(errors)

    # -- loading ------------------------------------------------------------------------

    def load(self, path: Path) -> dict | None:
        where = self.rel(path)
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            self.issues.error(where, f"invalid YAML: {exc}")
            return None
        if not isinstance(doc, dict):
            self.issues.error(where, "the file must be a mapping")
            return None
        for key_path in non_string_keys(doc):
            self.issues.error(where, f"key {key_path} isn't text: YAML reads on, off, yes and no as booleans (quote them)")
        try:
            return json.loads(json.dumps(doc))
        except (TypeError, ValueError) as exc:
            self.issues.error(where, f"doesn't become JSON as data/all.json needs ({exc}): quote dates")
            return None

    def rel(self, path: Path) -> str:
        try:
            return str(path.resolve().relative_to(self.root.resolve()))
        except ValueError:
            return str(path)

    def protocol(self, ref: str) -> dict | None:
        if ref not in self.protocols:
            path = self.root / "data" / "protocols" / f"{ref}.yaml"
            self.protocols[ref] = self.load(path) if path.is_file() else None
        return self.protocols[ref]

    # -- devices ------------------------------------------------------------------------

    def check_device(self, path: Path, doc: dict) -> None:
        where = self.rel(path)
        self.schema_errors(where, doc, self.device_validator)

        for key in doc:
            if key in LEGACY_KEYS:
                self.issues.warn(where, f"legacy top-level key '{key}'")
        if isinstance(doc.get("cc"), list) and not doc["cc"]:
            self.issues.warn(where, "no cc entries: OpenMIDI's validate_brand_yaml.py wants at least one")
        if isinstance(doc.get("device_type"), str) and doc["device_type"] not in KNOWN_DEVICE_TYPES:
            self.issues.warn(where, f"device_type {doc['device_type']!r} isn't one of {sorted(KNOWN_DEVICE_TYPES)}")
        for key in ("midi_inputs", "midi_outputs"):
            for port in doc.get(key) or []:
                if isinstance(port, dict) and port.get("type") not in KNOWN_PORT_TYPES:
                    self.issues.warn(where, f"{key}: port type {port.get('type')!r} isn't one of {sorted(KNOWN_PORT_TYPES)}")
        firmware = doc.get("firmware")
        if isinstance(firmware, str) and not FIRMWARE_RANGE.match(firmware):
            self.issues.warn(where, f"firmware {firmware!r} isn't a version range (\"3.80\", \">=1.18 <2.0\")")

        sources = self.check_sources(where, doc.get("sources"))
        self.check_source_refs(where, doc, sources)

        for list_name in CONTROL_LISTS:
            entries = doc.get(list_name)
            if not isinstance(entries, list):
                continue
            for index, entry in enumerate(entries):
                if isinstance(entry, dict):
                    self.check_control(f"{where}:{list_name}[{index}]", list_name, entry, entries)

        programs = doc.get("programs")
        if isinstance(programs, dict):
            self.check_programs(f"{where}:programs", programs)

        protocols = doc.get("protocols") or []
        used_refs = set()
        for index, use in enumerate(protocols):
            if isinstance(use, dict):
                used_refs |= self.check_protocol_use(f"{where}:protocols[{index}]", use)
        for index, send in enumerate(doc.get("sends") or []):
            message = send.get("message") if isinstance(send, dict) else None
            if isinstance(message, dict) and "protocol" in message:
                proto = self.protocol(message["protocol"])
                spot = f"{where}:sends[{index}]"
                if proto is None:
                    self.issues.error(spot, f"protocol {message['protocol']!r} isn't in data/protocols")
                elif message["id"] not in {m.get("id") for m in proto.get("messages", [])}:
                    self.issues.error(spot, f"protocol {message['protocol']!r} has no message {message['id']!r}")
                elif message["protocol"] not in used_refs:
                    self.issues.warn(spot, f"sends a message of {message['protocol']!r}, which protocols doesn't list")

        in_tree = (self.root / "data" / "brands").resolve() in path.resolve().parents
        if doc.get("covers") and self.mapping_files is not None and in_tree:
            brand = path.parent.name
            key = f"{brand}/{path.stem}"
            mapped = self.mapping_files.get(key, set())
            for model in doc["covers"]:
                if model not in mapped:
                    self.issues.error(where, f"covers {model!r}, but mapping.json doesn't point {brand}/{model} at this file")

    def check_sources(self, where: str, sources: object) -> set[str]:
        ids: set[str] = set()
        for source in sources or []:
            if not isinstance(source, dict) or "id" not in source:
                continue
            if source["id"] in ids:
                self.issues.error(where, f"source id {source['id']!r} is used twice")
            ids.add(source["id"])
        return ids

    def check_source_refs(self, where: str, node: object, sources: set[str], path: str = "") -> None:
        """Every 'source' a fact names is one of the file's sources."""
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "source" and isinstance(value, str):
                    if not sources:
                        self.issues.error(where, f"{path}/source names {value!r} but the file has no sources")
                    elif value not in sources:
                        self.issues.error(where, f"{path}/source {value!r} isn't one of the sources {sorted(sources)}")
                elif key not in ("sources", "inline"):
                    self.check_source_refs(where, value, sources, f"{path}/{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                self.check_source_refs(where, value, sources, f"{path}[{index}]")

    def check_role(self, where: str, holder: dict) -> None:
        role = holder.get("role")
        if role is None:
            if "slot" in holder:
                self.issues.error(where, "slot without a role")
            return
        spec = self.roles.get(role)
        if spec is None:
            self.issues.error(where, f"role {role!r} isn't in schema/roles.yaml (add it there by pull request)")
            return
        slot_rule = spec.get("slot", "optional")
        if slot_rule == "required" and "slot" not in holder:
            self.issues.error(where, f"role {role!r} needs a slot")
        if slot_rule == "never" and "slot" in holder:
            self.issues.error(where, f"role {role!r} takes no slot")

    def check_control(self, where: str, list_name: str, entry: dict, siblings: list) -> None:
        self.check_role(where, entry)
        kind = entry.get("kind")
        stray = (ALL_KIND_FIELDS - KIND_FIELDS.get(kind, set())) & entry.keys()
        if stray:
            self.issues.error(where, f"{sorted(stray)} belong to another kind than {kind!r}")

        low, high = to_int(entry.get("min")), to_int(entry.get("max"))
        if list_name == "cc":
            for field in ("value", "min", "max"):
                value = entry.get(field)
                number = to_int(value)
                if number is None and value is not None:
                    self.issues.warn(where, f"'{field}' is non-numeric ({value!r})")
                elif number is not None and not 0 <= number <= 127:
                    self.issues.error(where, f"'{field}' must be in 0-127, got {value!r}")
        if list_name == "sysex":
            self.check_template(where, entry.get("template"), entry.get("fields") or {}, set(), None)
        if low is not None and high is not None and low > high and kind is not None:
            self.issues.error(where, f"min {low} is above max {high}")

        def within(field: str, value: object) -> None:
            number = to_int(value)
            if number is None or low is None or high is None:
                return
            if not low <= number <= high:
                self.issues.error(where, f"{field} {number} is outside min..max ({low}..{high})")

        if kind == "toggle":
            on, off = to_int(entry.get("on_value")), to_int(entry.get("off_value"))
            within("on_value", on)
            within("off_value", off)
            if on is not None and on == off:
                self.issues.error(where, "on_value and off_value are the same")
            on_from = to_int(entry.get("on_from"))
            if on_from is not None and on is not None and off is not None:
                if not (min(on, off) < on_from <= max(on, off)) or (on < off):
                    self.issues.error(where, f"on_from {on_from} must lie above off_value {off} and at most on_value {on}")
        elif kind == "momentary":
            within("press", entry.get("press"))
            within("release", entry.get("release"))
        elif kind == "trigger":
            within("send", entry.get("send"))
        elif kind == "range":
            previous = None
            for point in entry.get("points") or []:
                midi = to_int(point[0]) if isinstance(point, list) and point else None
                within("a point", midi)
                if midi is not None and previous is not None and midi <= previous:
                    self.issues.error(where, f"points must ascend ({previous} then {midi})")
                previous = midi if midi is not None else previous
        elif kind == "choice":
            self.check_choices(where, entry.get("choices") or [], low, high, entry.get("role"))

        part_of = entry.get("part_of")
        if part_of is not None:
            self.check_part_of(where, list_name, entry, part_of, siblings)

    def check_choices(self, where: str, choices: list, low: int | None, high: int | None,
                      role: str | None = None) -> None:
        """Choices within min..max and not overlapping; a choice without a role has its entry's."""
        spans = []
        for index, choice in enumerate(choices):
            if not isinstance(choice, dict):
                continue
            self.check_role(f"{where}:choices[{index}]", {"role": role, **choice} if role else choice)
            start = choice.get("value", choice.get("from"))
            end = choice.get("value", choice.get("to"))
            if not isinstance(start, int) or not isinstance(end, int):
                continue
            if start > end:
                self.issues.error(where, f"choice {choice.get('name')!r}: from {start} is above to {end}")
            if low is not None and high is not None and (start < low or end > high):
                self.issues.error(where, f"choice {choice.get('name')!r} ({start}..{end}) is outside min..max ({low}..{high})")
            spans.append((start, end, choice.get("name")))
        spans.sort()
        for (a_start, a_end, a_name), (b_start, b_end, b_name) in zip(spans, spans[1:]):
            if b_start <= a_end:
                self.issues.error(where, f"choices {a_name!r} and {b_name!r} overlap")

    def check_part_of(self, where: str, list_name: str, entry: dict, target_name: str, siblings: list) -> None:
        number_key = {"cc": "value", "nrpn": "number", "notes": "number"}.get(list_name)
        targets = [s for s in siblings if isinstance(s, dict) and s.get("name") == target_name and s is not entry]
        if len(targets) != 1:
            self.issues.error(where, f"part_of {target_name!r}: {'no' if not targets else 'more than one'} entry of that name")
            return
        target = targets[0]
        if number_key and to_int(target.get(number_key)) != to_int(entry.get(number_key)):
            self.issues.error(where, f"part_of {target_name!r}, which is on another number")
        if target.get("part_of"):
            self.issues.error(where, f"part_of {target_name!r}, which is itself part of another")
        if "kind" not in target:
            self.issues.error(where, f"part_of {target_name!r}, which has no kind")
            return
        low, high = to_int(entry.get("min")), to_int(entry.get("max"))
        t_low, t_high = to_int(target.get("min")), to_int(target.get("max"))
        if None not in (low, high, t_low, t_high) and not (t_low <= low and high <= t_high):
            self.issues.error(where, f"its values {low}..{high} lie outside {target_name!r}'s ({t_low}..{t_high})")

    def check_programs(self, where: str, programs: dict) -> None:
        numbering = programs.get("numbering") or {}
        label = numbering.get("label")
        if isinstance(label, str):
            for field, spec in LABEL_FIELD.findall(label):
                if field not in ("bank", "slot", "n"):
                    self.issues.error(where, f"label field {{{field}}}: use {{bank}}, {{slot}} or {{n}}")
                if spec and not re.fullmatch(r"0?\d+|A|a", spec):
                    self.issues.error(where, f"label format {spec!r}: use a width (02) or A")
            if "{bank" in label and "per_bank" not in numbering:
                self.issues.error(where, "a label with {bank} needs numbering.per_bank")
        count = programs.get("count")
        banks, per_bank = numbering.get("banks"), numbering.get("per_bank")
        if isinstance(count, int) and isinstance(banks, int) and isinstance(per_bank, int) and banks * per_bank != count:
            self.issues.error(where, f"count {count} isn't banks * per_bank ({banks * per_bank})")
        bank_select = programs.get("bank_select") or {}
        if bank_select.get("meaning") == "setlist" and isinstance(count, int) and count > 128:
            self.issues.error(where, "a setlist holds at most 128 presets (one program change each)")
        if bank_select.get("values"):
            self.check_choices(f"{where}:bank_select", bank_select["values"], 0, 127)
        for index, named in enumerate(programs.get("named") or []):
            self.check_role(f"{where}:named[{index}]", named)

    def check_protocol_use(self, where: str, use: dict) -> set[str]:
        if "inline" in use:
            if isinstance(use["inline"], dict):
                self.check_protocol_doc(where + ":inline", use["inline"], None)
            return set()
        ref = use.get("ref")
        proto = self.protocol(ref) if isinstance(ref, str) else None
        if proto is None:
            self.issues.error(where, f"protocol {ref!r} isn't in data/protocols")
            return set()
        declared = set((proto.get("params") or {}).keys())
        given = set((use.get("params") or {}).keys())
        for missing in sorted(declared - given):
            self.issues.error(where, f"protocol {ref!r} needs param {missing!r}")
        for unknown in sorted(given - declared):
            self.issues.error(where, f"protocol {ref!r} has no param {unknown!r}")
        features = {m.get("feature") for m in proto.get("messages", []) if m.get("feature")}
        for feature in use.get("supports") or []:
            if feature not in features:
                self.issues.error(where, f"protocol {ref!r} has no feature {feature!r} (it has {sorted(features)})")
        return {ref}

    # -- protocols ----------------------------------------------------------------------

    def check_protocol_file(self, path: Path, doc: dict) -> None:
        self.check_protocol_doc(self.rel(path), doc, path.stem)

    def check_protocol_doc(self, where: str, doc: dict, file_id: str | None) -> None:
        self.schema_errors(where, doc, self.protocol_validator)
        if file_id is not None and doc.get("protocol") != file_id:
            self.issues.error(where, f"protocol id {doc.get('protocol')!r} isn't the file's name {file_id!r}")
        sources = self.check_sources(where, doc.get("sources"))
        self.check_source_refs(where, doc, sources)
        params = set((doc.get("params") or {}).keys())
        tables = set((doc.get("tables") or {}).keys())
        checksum = (doc.get("checksum") or {}).get("field")
        messages = [m for m in doc.get("messages") or [] if isinstance(m, dict)]
        ids = [m.get("id") for m in messages]
        for duplicate in sorted({i for i in ids if ids.count(i) > 1}):
            self.issues.error(where, f"message id {duplicate!r} is used twice")
        used_params: set[str] = set()
        for message in messages:
            spot = f"{where}:{message.get('id')}"
            fields = message.get("fields") or {}
            wants_checksum = checksum if message.get("checksum", True) else None
            used_params |= self.check_template(spot, message.get("template"), fields, params, wants_checksum, checksum)
            for name, field in fields.items():
                if isinstance(field, dict) and field.get("table") and field["table"] not in tables:
                    self.issues.error(spot, f"field {name!r}: no table {field['table']!r}")
                if isinstance(field, dict) and field.get("values"):
                    self.check_choices(f"{spot}:{name}", field["values"], None, None)
            if message.get("reply") and message["reply"] not in ids:
                self.issues.error(spot, f"reply {message['reply']!r} isn't one of the messages")
        for unused in sorted(params - used_params):
            self.issues.warn(where, f"param {unused!r} isn't used by any message")
        for name, table in (doc.get("tables") or {}).items():
            self.check_choices(f"{where}:tables.{name}", table, None, None)

    def check_template(self, where: str, template: object, fields: dict, params: set[str],
                       checksum: str | None, checksum_name: str | None = None) -> set[str]:
        """The template's {names} are params, fields or the checksum; every field is used."""
        if not isinstance(template, str):
            return set()
        tokens = template.split()
        names = []
        for token in tokens:
            match = TEMPLATE_TOKEN.match(token)
            if not match:
                self.issues.error(where, f"template token {token!r}: two hex digits or {{name}}")
            elif match.group(1):
                names.append(match.group(1))
        for duplicate in sorted({n for n in names if names.count(n) > 1}):
            self.issues.error(where, f"template uses {{{duplicate}}} twice")
        for name in names:
            if name not in fields and name not in params and name not in (checksum, checksum_name):
                self.issues.error(where, f"template's {{{name}}} is neither a field, a param nor the checksum")
        for name in fields:
            if name not in names:
                self.issues.error(where, f"field {name!r} isn't in the template")
        if checksum and checksum not in names:
            self.issues.error(where, f"template has no {{{checksum}}} (the protocol's checksum); say checksum: false if it carries none")
        if checksum is None and checksum_name and checksum_name in names:
            self.issues.error(where, f"template has {{{checksum_name}}} but says checksum: false")
        return {n for n in names if n in params}

    # -- mapping ------------------------------------------------------------------------

    def check_mapping(self) -> None:
        path = self.root / "data" / "mapping.json"
        where = self.rel(path)
        try:
            mapping = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            self.issues.error(where, f"can't read: {exc}")
            return
        files: dict[str, set[str]] = {}
        for brand in mapping.get("brands", []):
            for model in brand.get("models", []):
                target = model.get("file", model.get("value"))
                files.setdefault(f"{brand.get('value')}/{target}", set()).add(model.get("value"))
                if not (self.root / "data" / "brands" / brand.get("value", "") / f"{target}.yaml").is_file():
                    if "file" in model or (self.root / "data" / "brands").is_dir() and self.full_tree():
                        self.issues.error(where, f"{brand.get('value')}/{model.get('value')}: no file data/brands/{brand.get('value')}/{target}.yaml")
        self.mapping_files = files
        if self.full_tree():
            for yaml_path in sorted((self.root / "data" / "brands").glob("*/*.yaml")):
                key = f"{yaml_path.parent.name}/{yaml_path.stem}"
                if key not in files:
                    self.issues.error(self.rel(yaml_path), "not listed in mapping.json")

    def full_tree(self) -> bool:
        """A checkout of the whole repository, not this proposal's few files."""
        return len(list((self.root / "data" / "brands").glob("*/*.yaml"))) > 100

    # -- driving ------------------------------------------------------------------------

    def check_path(self, path: Path) -> None:
        doc = self.load(path)
        if doc is None:
            return
        if "protocol" in doc and "messages" in doc:
            self.check_protocol_file(path, doc)
        else:
            self.check_device(path, doc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("paths", nargs="*", type=Path, help="files, or folders to search for .yaml")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent,
                        help="the repository's root (the folder holding schema/ and data/)")
    parser.add_argument("--quiet-warnings", action="store_true", help="count warnings without listing them")
    args = parser.parse_args(argv)

    validator = Validator(args.root)
    if (args.root / "data" / "mapping.json").is_file():
        validator.check_mapping()
    targets = args.paths or [args.root / "data" / "brands", args.root / "data" / "protocols"]
    files: list[Path] = []
    for target in targets:
        files += sorted(target.rglob("*.yaml")) if target.is_dir() else [target]
    for path in files:
        validator.check_path(path)

    issues = validator.issues
    if not args.quiet_warnings:
        for warning in issues.warnings:
            print(f"WARNING: {warning}")
    for error in issues.errors:
        print(f"ERROR: {error}")
    print(f"\n{len(files)} file(s): {len(issues.errors)} error(s), {len(issues.warnings)} warning(s)")
    return 1 if issues.errors else 0


if __name__ == "__main__":
    sys.exit(main())
