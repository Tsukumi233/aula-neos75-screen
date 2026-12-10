"""The keyboard part of the service (in place of Aula Hub): keymap, both knobs written into the keyboard, lighting,
system settings, macros, advanced keys (tap dance), battery. Talks VIA to the keyboard's main controller (`neos75screen.via`); the screen is not
involved. The USB interface is opened for each request and closed again, so Aula Hub (or VIA) can still be used.

On the first successful read a backup of everything this can change is saved (`keyboard_backup.json` next to
the settings); `restore()` writes it back. The backup may hold keycodes that are otherwise never written (the
factory Fn+PrtSc screen reset): restoring them is allowed because they are the keyboard's own values.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

from .. import keycodes, via
from ..live import library

SENTINELS = range(0x68, 0x70)  # F13..F20 in preference order
KNOB_LABELS = {"cw": "音量旋钮顺时针", "ccw": "音量旋钮逆时针", "press": "音量旋钮按下"}

DEFINITION = "AULA-Neos75_via_v3.json"


def definition_paths() -> list[Path]:
    return [library.ROOT / "design" / "official" / DEFINITION]


class KeyboardControl:
    _CATALOG: dict | None = None

    def __init__(self, data_dir: Path, opener=None, log=None, simulated: bool = False) -> None:  # noqa: ANN001
        self.backup_path = data_dir / "keyboard_backup.json"
        self.knob_enhance_path = data_dir / "knob_via_tx.json"
        self.names_path = data_dir / "keyboard_names.json"     # our own labels for macros and advanced keys
        self.definition = via.load_definition(*definition_paths())
        self._layout_cache: list[dict] | None | bool = False
        self._opener = opener or (lambda: via.Keyboard.open(self.definition))
        self._log = log or (lambda message: None)
        self._lock = threading.RLock()
        self.last_error: str | None = None
        self.simulated = simulated          # --fake: a simulated keyboard, never the user's

    def _with(self, fn):  # noqa: ANN001, ANN202
        with self._lock:
            kb = self._opener()
            try:
                result = fn(kb)
                self.last_error = None
                return result
            finally:
                kb.close()

    # --- reads ---

    def state(self) -> dict:
        backup_info: list[tuple[bool, str | None]] = []

        def read(kb: via.Keyboard) -> dict:
            layers = kb.layer_count()
            km = kb.keymap(layers)
            data = {"connection": kb.connection, "protocol": kb.protocol(), "layers": layers,
                    "rows": kb.rows, "cols": kb.cols, "keymap": km, "encoders": kb.encoders(layers, keymap=km),
                    "lighting": kb.lighting(), "system": kb.system(), "battery": kb.battery()}
            data.update(self._extras(kb))
            backup_info.append(self._ensure_backup(data))
            data.pop("macro_bytes", None)
            return data
        data = self._with(read)
        codes = {c for layer in data["keymap"] for row in layer for c in row}
        codes |= {v for layer in data["encoders"] for knob in layer for v in knob.values()}
        codes |= {td[f] for td in data.get("tap_dances") or [] for f in via.TD_FIELDS}
        data["names"] = {str(c): keycodes.describe(c) for c in sorted(codes)}
        data["layout"] = self.layout()
        data["backup"], data["backup_time"] = backup_info[0] if backup_info else (self.backup_path.exists(), None)
        data["labels"] = self.labels()
        data["simulated"] = self.simulated
        return data

    @staticmethod
    def _extras(kb: via.Keyboard) -> dict:
        """Macros and advanced keys; None each when the keyboard does not answer them (they are not essential)."""
        out: dict = {"macros": None, "macro_space": None, "macro_bytes": None, "tap_dances": None}
        try:
            count, size = kb.macro_info()
            raw = kb.macro_bytes()
            out["macros"] = via.parse_macros(raw, count)
            out["macro_bytes"] = raw.hex()
            out["macro_space"] = {"count": count, "size": size, "used": len(via.encode_macros(out["macros"]))}
        except (via.ViaError, ValueError):
            pass
        try:
            out["tap_dances"] = kb.tap_dances()
        except (via.ViaError, ValueError):
            pass
        return out

    def labels(self) -> dict:
        try:
            data = json.loads(self.names_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return {"macros": dict(data.get("macros") or {}), "tap_dances": dict(data.get("tap_dances") or {})}

    def set_label(self, kind: str, index: int, name: str) -> dict:
        if kind not in ("macros", "tap_dances"):
            raise ValueError("kind is macros or tap_dances")
        data = self.labels()
        name = str(name).strip()[:24]
        if name:
            data[kind][str(index)] = name
        else:
            data[kind].pop(str(index), None)
        self.names_path.parent.mkdir(parents=True, exist_ok=True)
        self.names_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data

    def layout(self) -> list[dict] | None:
        """Key positions from the official definition (KLE rows): [{row, col, x, y, w, h, encoder?}]."""
        if not self.definition:
            return None
        if self._layout_cache is False:
            self._layout_cache = kle_keys(self.definition["layouts"]["keymap"])
        return self._layout_cache  # type: ignore[return-value]

    def battery(self) -> dict | None:
        return self._with(lambda kb: kb.battery())

    @classmethod
    def catalog(cls) -> dict:
        if cls._CATALOG is None:
            cls._CATALOG = {
                "keycodes": keycodes.catalog(),
                "effects": [{"id": k, "name": v, "speed": k not in via.NO_SPEED, "color": k not in via.NO_COLOR}
                            for k, v in via.EFFECTS.items()],
                "system": [{"item": item, "label": label, "options": [{"value": v, "label": t} for v, t in opts.items()]}
                           for item, (label, opts) in via.SYSTEM_ITEMS.items()],
                "knobs": [{"encoder": 1, "label": "屏幕旋钮"}, {"encoder": 0, "label": "音量旋钮"}],
            }
        return cls._CATALOG

    # --- writes ---

    def set_key(self, layer: int, row: int, col: int, keycode: int) -> dict:
        self._backup_first()
        value = self._with(lambda kb: kb.set_keycode(layer, row, col, keycode))
        self._log(f"keyboard: layer {layer} key {row},{col} = {keycodes.describe(value)['label']}")
        return keycodes.describe(value)

    def set_knob(self, layer: int, encoder: int, gesture: str, keycode: int) -> dict:
        """gesture: cw, ccw (the encoder) or press (its matrix key)."""
        self._backup_first()
        if gesture == "press":
            row, col = via.KNOB_PRESS[encoder]
            value = self._with(lambda kb: kb.set_keycode(layer, row, col, keycode))
        elif gesture in ("cw", "ccw"):
            value = self._with(lambda kb: kb.set_encoder(layer, encoder, gesture == "cw", keycode))
        else:
            raise ValueError("gesture is cw, ccw or press")
        self._log(f"keyboard: layer {layer} knob {encoder} {gesture} = {keycodes.describe(value)['label']}")
        return keycodes.describe(value)

    # --- reversible volume-knob bindings ---

    def _knob_tx(self) -> dict | None:
        try:
            return json.loads(self.knob_enhance_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def _save_knob_tx(self, tx: dict) -> None:
        if not tx["slots"]:
            self.knob_enhance_path.unlink(missing_ok=True)
            return
        tmp = self.knob_enhance_path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(tx, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(self.knob_enhance_path)

    @staticmethod
    def _knob_read(kb, layer: int, slot: str) -> int:
        if slot == "press":
            return kb.keycode(layer, *via.KNOB_PRESS[0])
        return kb.encoder(layer, 0, slot == "cw")

    @staticmethod
    def _knob_write(kb, layer: int, slot: str, code: int) -> None:
        # Both VIA setters read the same slot back through SafeApi.
        if slot == "press":
            actual = kb.set_keycode(layer, *via.KNOB_PRESS[0], code)
        elif slot in ("cw", "ccw"):
            actual = kb.set_encoder(layer, 0, slot == "cw", code)
        else:
            raise ValueError(f"未知旋钮位置 {slot}")
        if actual != code:
            raise via.ViaError(f"{KNOB_LABELS[slot]} 校验失败，期望 {code:#06x}，读到 {actual:#06x}")

    def _knob_status(self, tx: dict | None, kb=None) -> dict:
        tx = tx or {}
        active = tx.get("status") == "active"
        slots = []
        for row in tx.get("slots", []):
            slot, original, sentinel = row["slot"], row["original"], row["sentinel"]
            item = dict(row, label=KNOB_LABELS[slot], original_desc=keycodes.describe(original),
                        sentinel_desc=keycodes.describe(sentinel))
            if kb is not None:
                current = self._knob_read(kb, tx["layer"], slot)
                item.update(current=current, current_desc=keycodes.describe(current),
                            matches_sentinel=current == sentinel, conflict=current not in (original, sentinel, row.get("previous_sentinel")))
            slots.append(item)
        return {"active": active, "status": tx.get("status", "inactive"), "layer": tx.get("layer"),
                "include_press": tx.get("include_press", False), "slots": slots, "created_at": tx.get("created_at"),
                "via_keys": {s["slot"]: s["sentinel_desc"]["label"].lower() for s in slots} if active else {},
                "simulated": self.simulated}

    def knob_enhance_status(self, live: bool = False) -> dict:
        with self._lock:
            tx = self._knob_tx()
            if live and tx:
                return self._with(lambda kb: self._knob_status(tx, kb))
            return self._knob_status(tx)

    @staticmethod
    def _knob_layout(kb, layer):
        layers = kb.layer_count()
        if type(layer) is not int or not 0 <= layer < layers:
            raise ValueError("键盘层号超出范围")
        km = kb.keymap(layers)
        encoders = kb.encoders(layers, keymap=km)
        press_row, press_col = via.KNOB_PRESS[0]
        knob = encoders[layer][0].copy()
        occupied = {}
        fingerprint_codes = []
        for index, matrix in enumerate(km):
            for r, row in enumerate(matrix):
                for c, code in enumerate(row):
                    if (index, r, c) == (layer, press_row, press_col):
                        continue
                    fingerprint_codes.append(code)
                    if code in SENTINELS:
                        occupied[code] = f"层 {index} 按键 ({r}, {c})"
            for encoder, slots in enumerate(encoders[index]):
                if (index, encoder) == (layer, 0):
                    continue
                for direction in ("cw", "ccw"):
                    code = slots[direction]
                    fingerprint_codes.append(code)
                    if code in SENTINELS:
                        occupied[code] = f"层 {index} 旋钮 {encoder} {direction}"
        fingerprint = hashlib.sha256(json.dumps(fingerprint_codes).encode("ascii")).hexdigest()
        return {"connection": kb.connection, "serial": kb.serial, "fingerprint": fingerprint}, knob, occupied

    @staticmethod
    def _check_knob_device(tx, live, knob):
        saved = tx.get("device")
        if not saved:  # Journals created before device identities used per-slot comparisons.
            return
        if saved.get("serial") and live["serial"]:
            mismatch = saved["serial"] != live["serial"]
        else:
            mismatch = (saved["fingerprint"] != live["fingerprint"]
                        and not all(knob[r["slot"]] in (r["sentinel"], r.get("previous_sentinel"))
                                    for r in tx["slots"]))
        if mismatch:
            raise ValueError("当前键盘与旋钮事务记录的设备不匹配，请连接原键盘。")

    def enable_knob_enhance(self, *, layer: int = 0, include_press: bool = False) -> dict:
        def enable(kb):
            if type(include_press) is not bool:
                raise ValueError("include_press 应为布尔值")
            previous = self._knob_tx()
            if previous and (previous["status"] != "active" or previous["layer"] != layer):
                raise ValueError("已有旋钮增强事务，请先还原")
            rows = {row["slot"]: row for row in previous["slots"]} if previous else {}
            device, knob, occupied = self._knob_layout(kb, layer)
            if previous:
                self._check_knob_device(previous, device, knob)
            if not include_press:
                press = rows["press"]["original"] if "press" in rows else knob["press"]
                if press in SENTINELS:
                    occupied[press] = KNOB_LABELS["press"]
            wanted_slots = ("cw", "ccw", "press") if include_press else ("cw", "ccw")
            assigned = {slot: rows[slot]["sentinel"] for slot in wanted_slots
                        if slot in rows and rows[slot]["sentinel"] not in occupied}
            missing = [slot for slot in wanted_slots if slot not in assigned]
            free = [code for code in SENTINELS if code not in occupied and code not in assigned.values()]
            if len(free) < len(missing):
                conflicts = "，".join(f"F{k - 0x68 + 13}（{v}）" for k, v in sorted(occupied.items()))
                raise ValueError(f"可用增强功能键不足，已占用：{conflicts}")
            assigned.update(zip(missing, free))
            selected, changes = [], []
            for slot in KNOB_LABELS:
                wanted = slot != "press" or include_press
                if not wanted and slot not in rows:
                    continue
                current = knob[slot]
                if slot not in rows:
                    if keycodes.forbidden(current):
                        raise ValueError(f"{KNOB_LABELS[slot]} 包含受保护键码 {current:#06x}")
                    rows[slot] = {"slot": slot, "original": current, "sentinel": assigned[slot]}
                elif current != rows[slot]["sentinel"] and (wanted or current != rows[slot]["original"]):
                    raise ValueError(f"{KNOB_LABELS[slot]} 已被修改，请先还原")
                if wanted:
                    active = dict(rows[slot], sentinel=assigned[slot])
                    if active["sentinel"] != rows[slot]["sentinel"]:
                        # Either mapping may be live after an interrupted reassignment.
                        rows[slot] = dict(active, previous_sentinel=rows[slot]["sentinel"])
                    selected.append(active)
                target = assigned[slot] if wanted else rows[slot]["original"]
                if current != target:
                    changes.append((slot, current, target))

            if previous and previous["include_press"] == include_press and not changes:
                return self._knob_status(previous)
            created = previous["created_at"] if previous else time.strftime("%Y-%m-%d %H:%M:%S")
            tx = {"layer": layer, "include_press": include_press, "created_at": created,
                  "device": (previous or {}).get("device", device), "status": "pending", "slots": list(rows.values())}
            self._save_knob_tx(tx)  # include the press until its restoration has been verified
            attempted = []
            try:
                for slot, current, target in changes:
                    attempted.append((slot, current, target))
                    self._knob_write(kb, layer, slot, target)
                tx.update(status="active", slots=selected)
                self._save_knob_tx(tx)
            except Exception:
                # Include the failed write: it may have reached EEPROM before the read-back failed.
                unresolved = set()
                for slot, current, target in reversed(attempted):
                    try:
                        if self._restore_slot(kb, layer, slot, current, target):
                            continue
                    except Exception:
                        pass  # keep the original in the journal for a subsequent restore
                    unresolved.add(slot)
                if unresolved:
                    unresolved.update(row["slot"] for row in (previous or {}).get("slots", []))
                    self._save_knob_tx(dict(tx, status="pending", slots=[rows[s] for s in rows if s in unresolved]))
                else:
                    self._save_knob_tx(previous or {"slots": []})
                raise
            return self._knob_status(tx)

        with self._lock:
            self._backup_first()
            return self._with(enable)

    def _restore_slot(self, kb, layer: int, slot: str, original: int, sentinel: int,
                      force: bool = False, previous_sentinel: int | None = None) -> bool:
        current = self._knob_read(kb, layer, slot)
        if current == original:
            return True
        if current not in (sentinel, previous_sentinel) and not force:
            return False
        self._knob_write(kb, layer, slot, original)
        return True

    def _restore_knob_slots(self, kb, tx: dict, force: bool) -> dict:
        if not force and tx.get("device"):
            device, knob, _ = self._knob_layout(kb, tx["layer"])
            self._check_knob_device(tx, device, knob)
        tx["status"] = "pending"
        self._save_knob_tx(tx)
        remaining, conflicts, errors = [], [], []
        layer = tx["layer"]
        for row in tx["slots"]:
            slot, original = row["slot"], row["original"]
            try:
                if self._restore_slot(kb, layer, slot, original, row["sentinel"], force, row.get("previous_sentinel")):
                    continue
                conflicts.append(slot)
            except Exception as exc:  # continue restoring independent slots; retain unknown outcomes for a retry
                errors.append(f"{slot}: {exc}")
            remaining.append(row)
        tx.update(slots=remaining, status="pending" if errors else "conflict")
        self._save_knob_tx(tx)
        if errors:
            raise via.ViaError("还原未完成：" + "，".join(errors))
        return {**self._knob_status(tx if remaining else None), "conflicts": conflicts}

    def restore_knob_enhance(self, *, force: bool = False) -> dict:
        if type(force) is not bool:
            raise ValueError("force 应为布尔值")
        with self._lock:
            tx = self._knob_tx()
            if not tx:
                return {**self._knob_status(None), "conflicts": []}
            return self._with(lambda kb: self._restore_knob_slots(kb, tx, force))

    def set_lighting(self, changes: dict) -> dict:
        allowed = {k: changes[k] for k in ("brightness", "effect", "speed", "hue", "saturation") if k in changes}
        self._backup_first()
        return self._with(lambda kb: kb.set_lighting(**allowed))

    def set_system(self, item: int, value: int) -> int:
        self._backup_first()
        return self._with(lambda kb: kb.set_system(item, value))

    def set_macros(self, macros: list) -> dict:
        if not isinstance(macros, list) or not all(isinstance(m, list) for m in macros):
            raise ValueError("macros is a list of action lists")
        self._backup_first()

        def write(kb: via.Keyboard) -> dict:
            result = kb.set_macros(macros)
            count, size = kb.macro_info()
            return {"macros": result, "macro_space": {"count": count, "size": size,
                                                       "used": len(via.encode_macros(result))}}
        out = self._with(write)
        self._log(f"keyboard: macros written ({out['macro_space']['used']} of {out['macro_space']['size']} bytes)")
        return out

    def set_tap_dance(self, index: int, entry: dict) -> dict:
        self._backup_first()
        args = {f: int(entry.get(f) or 0) for f in via.TD_FIELDS}
        args["term"] = int(entry.get("term", 200))
        td = self._with(lambda kb: kb.set_tap_dance(index, **args))
        self._log(f"keyboard: advanced key {index + 1} written")
        names = {str(td[f]): keycodes.describe(td[f]) for f in via.TD_FIELDS}
        return {**td, "names": names}

    def restore(self) -> dict:
        """Write the backup back: keymap, knobs, lighting and system settings."""
        backup = json.loads(self.backup_path.read_text(encoding="utf-8"))

        def write(kb: via.Keyboard) -> int:
            changed = 0
            now = kb.keymap(len(backup["keymap"]))
            for l, layer in enumerate(backup["keymap"]):
                for r, row in enumerate(layer):
                    for c, code in enumerate(row):
                        if now[l][r][c] != code:
                            allow = {code} if keycodes.forbidden(code) else set()
                            kb.set_keycode(l, r, c, code, allow=allow)
                            changed += 1
            for l, layer in enumerate(backup["encoders"]):
                for e, knob in enumerate(layer):
                    for gesture in ("cw", "ccw"):
                        if kb.encoder(l, e, gesture == "cw") != knob[gesture]:
                            kb.set_encoder(l, e, gesture == "cw", knob[gesture])
                            changed += 1
            light = backup["lighting"]
            kb.set_lighting(**light)
            for item, value in backup["system"].items():
                if int(item) in via.SYSTEM_ITEMS:
                    kb.set_system(int(item), value)
            if backup.get("macro_bytes") is not None and kb.macro_bytes().hex() != backup["macro_bytes"]:
                kb.set_macro_bytes(bytes.fromhex(backup["macro_bytes"]).rstrip(b"\x00"))
                changed += 1
            for td in backup.get("tap_dances") or []:
                if kb.tap_dance(td["index"]) != td:
                    kb.set_tap_dance(td["index"], **{k: td[k] for k in (*via.TD_FIELDS, "term")})
                    changed += 1
            return changed
        changed = self._with(write)
        self._log(f"keyboard: restored the backup ({changed} keys/knob slots changed)")
        return {"changed": changed}

    # --- backup ---

    def _ensure_backup(self, data: dict) -> tuple[bool, str | None]:
        if self.backup_path.exists():
            # backups from before macros and advanced keys: add them the first time they can be read
            try:
                backup = json.loads(self.backup_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return True, None
            missing = {k: data[k] for k in ("macro_bytes", "tap_dances") if k not in backup and data.get(k) is not None}
            if missing:
                backup.update(missing)
                self._write_backup(backup)
            return True, backup.get("time")
        backup = {k: data[k] for k in ("keymap", "encoders", "lighting", "system")}
        backup.update({k: data[k] for k in ("macro_bytes", "tap_dances") if data.get(k) is not None})
        backup["time"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self._write_backup(backup)
        self._log(f"keyboard: backup saved to {self.backup_path}")
        return True, backup["time"]

    def _write_backup(self, backup: dict) -> None:
        self.backup_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.backup_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(backup, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.backup_path)

    def _backup_first(self) -> None:
        if not self.backup_path.exists():
            self.state()


def kle_keys(rows: list) -> list[dict]:
    """Key rectangles with their matrix position from the KLE rows of a VIA definition, parsed with pykle_serial
    (MIT, a port of keyboard-layout-editor's kle-serial, which the VIA app uses too). As in VIA, the top-left
    label is "row,col" and label 4 is "e<n>" for an encoder."""
    import pykle_serial
    keys = []
    for key in pykle_serial.deserialize(rows).keys:
        labels = key.labels
        pos = (labels[0] or "").strip()
        if "," not in pos:
            continue
        r, c = (int(v) for v in pos.split(",")[:2])
        item = {"row": r, "col": c, "x": key.x, "y": key.y, "w": key.width, "h": key.height}
        encoder = labels[4] if len(labels) > 4 else None
        if encoder and encoder.startswith("e"):
            item["encoder"] = int(encoder[1:] or 0)
        keys.append(item)
    return keys
