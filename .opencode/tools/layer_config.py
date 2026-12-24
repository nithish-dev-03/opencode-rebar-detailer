#!/usr/bin/env python3
"""Read and enforce the general layer configuration in ``config.md``.

``config.md`` at the project root is the single source of truth for layer names,
colors, linetypes and which layer each drawn object must use.  The Markdown
tables in that file are parsed directly so that editing ``config.md`` is all
that is needed to change the standard (there is no duplicated machine block).
"""
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
DEFAULT_CONFIG = PROJECT_ROOT / "config.md"

COLOR_NAMES = {
    "red": 1,
    "yellow": 2,
    "green": 3,
    "cyan": 4,
    "blue": 5,
    "magenta": 6,
    "white": 7,
    "black": 7,
    "grey": 8,
    "gray": 8,
}

# Markdown linetype labels -> candidate AutoCAD linetype names (normalized).
LINETYPE_ALIASES = {
    "continuous": ["CONTINUOUS"],
    "hidden": ["HIDDEN"],
    "center": ["CENTER"],
    "breakline": ["BREAK LINE", "BREAKLINE", "CONTINUOUS"],
    "phantom": ["PHANTOM"],
    "zigzag": ["ZIGZAG"],
    "dot": ["DOT"],
}


def _norm(value):
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _clean_cell(cell):
    s = str(cell or "").strip().strip("`").strip()
    return "" if s in {"-", "—", "–", "n/a", "none", ""} else s


def _parse_aci(color_text, aci_text=None):
    if aci_text is not None:
        a = str(aci_text).strip()
        if a.isdigit():
            return int(a)
    s = str(color_text or "").strip().lower()
    if s.isdigit():
        return int(s)
    key = re.sub(r"[^a-z]+", "", s)
    if key in COLOR_NAMES:
        return COLOR_NAMES[key]
    raise RuntimeError(f"Unsupported layer color in config.md: {color_text!r} (ACI {aci_text!r})")


def _canonical_linetype(label):
    key = _norm(label)
    if key in LINETYPE_ALIASES:
        return LINETYPE_ALIASES[key][0]
    return "CONTINUOUS" if not label else str(label).strip().upper()


def _markdown_tables(text):
    tables, cur = [], []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("|") and s.endswith("|"):
            cells = [c.strip() for c in s[1:-1].split("|")]
            cur.append(cells)
        else:
            if cur:
                tables.append(cur)
                cur = []
    if cur:
        tables.append(cur)
    out = []
    for rows in tables:
        if not rows:
            continue
        # drop separator row like | --- | :--- |
        data = [r for r in rows if not all(re.fullmatch(r":?-{2,}:?", c.strip()) for c in r if c.strip())]
        if len(data) >= 2:
            out.append(data)
    return out


def load_layer_config(path=None):
    """Parse ``config.md`` and return ``(config_dict, resolved_path)``."""
    cfg_path = Path(path).expanduser().resolve() if path else DEFAULT_CONFIG
    if not cfg_path.is_file():
        raise RuntimeError(
            f"Layer config file not found: {cfg_path}. Create config.md before drawing or updating a drawing."
        )
    text = cfg_path.read_text(encoding="utf-8")
    tables = _markdown_tables(text)

    layers = []
    objects = {}
    settings = {}
    found_layers = found_objects = False
    for table in tables:
        header = [h.strip().lower() for h in table[0]]
        if "layer name" in header and any("line type" in h for h in header):
            found_layers = True
            idx = {h: i for i, h in enumerate(header)}
            i_name = idx["layer name"]
            i_color = idx.get("color", 1)
            i_aci = idx.get("aci")
            i_lt = next(i for i, h in enumerate(header) if "line type" in h)
            i_alias = next((i for i, h in enumerate(header) if "also matches" in h or "alias" in h), None)
            for row in table[1:]:
                if len(row) <= max(i_name, i_color, i_lt):
                    continue
                name = _clean_cell(row[i_name])
                if not name:
                    continue
                color_text = _clean_cell(row[i_color])
                aci_text = _clean_cell(row[i_aci]) if i_aci is not None and i_aci < len(row) else None
                lt_label = _clean_cell(row[i_lt]) or "Continuous"
                aci = _parse_aci(color_text or aci_text, aci_text)
                aliases = []
                if i_alias is not None and i_alias < len(row):
                    raw = _clean_cell(row[i_alias])
                    if raw:
                        aliases = [a.strip() for a in re.split(r"[,;/]", raw) if a.strip()]
                entry = {
                    "name": name,
                    "color": color_text or str(aci),
                    "aci": aci,
                    "linetype_label": lt_label,
                    "linetype": _canonical_linetype(lt_label),
                    "aliases": aliases,
                }
                # Repeated layer name = allowed variant of the same layer.
                base = next((e for e in layers if _norm(e["name"]) == _norm(name)), None)
                if base is None:
                    entry["variants"] = []
                    layers.append(entry)
                else:
                    base.setdefault("variants", []).append({
                        "color": entry["color"],
                        "aci": entry["aci"],
                        "linetype_label": entry["linetype_label"],
                        "linetype": entry["linetype"],
                    })
        elif "object" in header and "layer" in header:
            found_objects = True
            idx = {h: i for i, h in enumerate(header)}
            i_obj = idx["object"]
            i_layer = idx["layer"]
            for row in table[1:]:
                if len(row) <= max(i_obj, i_layer):
                    continue
                obj = _clean_cell(row[i_obj])
                layer = _clean_cell(row[i_layer])
                if obj and layer:
                    objects[_norm(obj)] = layer
        elif "setting" in header and "value" in header:
            idx = {h: i for i, h in enumerate(header)}
            i_set = idx["setting"]
            i_val = idx["value"]
            i_desc = next((i for i, h in enumerate(header) if "description" in h or "note" in h), None)
            for row in table[1:]:
                if len(row) <= max(i_set, i_val):
                    continue
                key = _clean_cell(row[i_set]).strip("`").strip().lower().replace(" ", "_")
                val = _clean_cell(row[i_val]).strip("`").strip()
                if not key:
                    continue
                desc = _clean_cell(row[i_desc]) if i_desc is not None and i_desc < len(row) else ""
                settings[key] = {"value": val, "description": desc}

    if not found_layers:
        raise RuntimeError(f"No layer table found in {cfg_path} (expected columns: Layer Name, Color, ACI, Line Type, Also matches).")
    if not found_objects:
        raise RuntimeError(f"No Object -> Layer mapping table found in {cfg_path}.")
    if not layers:
        raise RuntimeError(f"Layer table in {cfg_path} is empty.")
    return {"layers": layers, "objects": objects, "settings": settings, "path": str(cfg_path)}, cfg_path


def _parse_bool_setting(value, key):
    s = str(value or "").strip().strip("`").strip().lower()
    if s in {"true", "yes", "y", "1", "on", "enable", "enabled"}:
        return True
    if s in {"false", "no", "n", "0", "off", "disable", "disabled"}:
        return False
    raise RuntimeError(
        f"Invalid boolean value for workflow setting '{key}' in config.md: {value!r}. "
        "Use true or false."
    )


def build_template_enabled(config):
    """Return the ``build_template`` workflow flag from loaded config.md.

    Missing flag defaults to False (manual drawing brief) so template creation
    is never enabled implicitly.
    """
    entry = (config.get("settings") or {}).get("build_template")
    if entry is None:
        return False
    return _parse_bool_setting(entry.get("value"), "build_template")


class LayerResolver:
    """Resolve mapped object roles to real layers in a DXF document.

    Existing layers are reused as-is (with property mismatch warnings).  Missing
    layers are only created when an object actually needs them, using the
    color/linetype from config.md.
    """

    def __init__(self, doc, config):
        self.doc = doc
        self.config = config
        self.layer_entries = {}
        for entry in config["layers"]:
            self.layer_entries.setdefault(_norm(entry["name"]), entry)
        self._resolved = {}
        self.created = []
        self.warnings = []
        self.used = {}

    def _find_existing_layer(self, entry):
        candidates = {_norm(entry["name"])}
        for a in entry.get("aliases", []):
            candidates.add(_norm(a))
        for layer in self.doc.layers:
            if _norm(layer.dxf.name) in candidates:
                return layer
        return None

    def _find_existing_linetype(self, linetype_label):
        candidates = LINETYPE_ALIASES.get(_norm(linetype_label))
        if not candidates:
            candidates = [str(linetype_label).strip().upper()]
        existing = {_norm(lt.dxf.name): lt.dxf.name for lt in self.doc.linetypes}
        for cand in candidates:
            if _norm(cand) in existing:
                return existing[_norm(cand)]
        return None

    def _properties_match(self, entry, layer):
        variants = [entry] + list(entry.get("variants") or [])
        actual_lt = str(layer.dxf.linetype).upper()
        for v in variants:
            if v["aci"] == int(layer.dxf.color) and _norm(v["linetype"]) == _norm(actual_lt):
                return True
        return False

    def _describe_mismatch(self, entry, layer):
        desired = f"{entry['color']} (ACI {entry['aci']})/{entry['linetype']}"
        if entry.get("variants"):
            desired += " or one of: " + ", ".join(
                f"{v['color']} (ACI {v['aci']})/{v['linetype']}" for v in entry["variants"]
            )
        return (
            f"Existing layer '{layer.dxf.name}' has color ACI {layer.dxf.color} / linetype "
            f"{layer.dxf.linetype}; config.md lists {desired}. Reused unchanged (not modified)."
        )

    def layer_for(self, object_key):
        obj_key = _norm(object_key)
        if obj_key in self._resolved:
            return self._resolved[obj_key]
        target = self.config["objects"].get(obj_key)
        if not target:
            raise RuntimeError(f"config.md has no Object -> Layer mapping for '{object_key}'.")
        entry = self.layer_entries.get(_norm(target))
        if entry is None:
            raise RuntimeError(
                f"config.md maps object '{object_key}' to layer '{target}', but that layer is not in the layer table."
            )

        layer = self._find_existing_layer(entry)
        if layer is not None:
            if not self._properties_match(entry, layer):
                msg = self._describe_mismatch(entry, layer)
                if msg not in self.warnings:
                    self.warnings.append(msg)
            actual = layer.dxf.name
        else:
            actual = entry["name"]
            lt_name = self._find_existing_linetype(entry["linetype_label"])
            if lt_name is None:
                msg = (
                    f"Linetype '{entry['linetype_label']}' for layer '{actual}' is not defined in the drawing; "
                    "created the layer with Continuous instead."
                )
                if msg not in self.warnings:
                    self.warnings.append(msg)
                lt_name = "CONTINUOUS" if "CONTINUOUS" in self.doc.linetypes else "BYLAYER"
            self.doc.layers.add(actual, color=int(entry["aci"]), linetype=lt_name)
            self.created.append(actual)
        self._resolved[obj_key] = actual
        self.used[object_key] = actual
        return actual

    def cleanup_legacy_layers(self, prefixes=("REBAR_DETAIL_",)):
        """Remove unused layers created by the old ad-hoc naming scheme."""
        removed = []
        for layer in list(self.doc.layers):
            name = layer.dxf.name
            if not str(name).upper().startswith(tuple(p.upper() for p in prefixes)):
                continue
            if _layer_in_use(self.doc, name):
                continue
            try:
                self.doc.layers.remove(name)
                removed.append(name)
            except Exception:
                pass
        return removed


def _layer_in_use(doc, layer_name):
    wanted = str(layer_name).lower()

    def scan(container):
        for e in container:
            try:
                if str(e.dxf.get("layer", "")).lower() == wanted:
                    return True
            except Exception:
                continue
        return False

    if scan(doc.modelspace()):
        return True
    for layout in doc.layouts:
        if scan(layout):
            return True
    for block in doc.blocks:
        if scan(block):
            return True
    return False


if __name__ == "__main__":
    import json
    cfg, path = load_layer_config()
    print(json.dumps({
        "path": str(path),
        "settings": cfg.get("settings", {}),
        "build_template": build_template_enabled(cfg),
        "layers": cfg["layers"],
        "objects": cfg["objects"],
    }, indent=2))
