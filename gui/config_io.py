"""Conversion helpers between libconf's AttrDict/tuple tree and a plain JSON-friendly
dict/list tree.

JSON (and JavaScript) numbers have no separate int/float types, so a whole-number
float like 120.0 would be indistinguishable from the int 120 once it crosses into
the browser. libconfig itself DOES distinguish them (120.0 vs 120 serialize
differently), and RTLSDR-Airband's own parser cares about that distinction for some
fields. To preserve it, every scalar leaf is sent to the frontend wrapped as
{"__scalar__": true, "type": "int"|"float"|"bool"|"string", "value": ...} instead of
a bare JSON value, so the original libconfig type always round-trips correctly.
"""
import json
import re

import libconf

# libconf.dump_value() formats a Python bool with plain str.format(), which
# yields "True"/"False" (Python's capitalization) - but real libconfig++ (what
# rtl_airband actually links against) only recognizes the lowercase keywords
# true/false as boolean literals; "True" is a syntax error to it. libconf's own
# reader is case-insensitive on the way in, so writing and re-reading a config
# with this module round-trips fine and never surfaces the bug - only the real
# engine ever rejects it. Patched narrowly here rather than relying on
# something a real libconfig++ user configures for themselves.
_original_dump_value = libconf.dump_value


def _dump_value_lowercase_bool(key, value, f, indent=0):
    if isinstance(value, bool):
        spaces = " " * indent
        key_prefix = (key + " = ") if key is not None else ""
        f.write("{}{}{}".format(spaces, key_prefix, "true" if value else "false"))
        return
    _original_dump_value(key, value, f, indent)


libconf.dump_value = _dump_value_lowercase_bool


def _wrap_scalar(v):
    if isinstance(v, bool):
        t = "bool"
    elif isinstance(v, float):
        t = "float"
    elif isinstance(v, int):
        t = "int"
    else:
        t = "string"
        v = "" if v is None else str(v)
    return {"__scalar__": True, "type": t, "value": v}


def _unwrap_scalar(obj):
    t = obj.get("type")
    v = obj.get("value")
    if t == "bool":
        return bool(v)
    if t == "int":
        try:
            return int(v)
        except (TypeError, ValueError):
            return 0
    if t == "float":
        try:
            return float(v)
        except (TypeError, ValueError):
            return 0.0
    return "" if v is None else str(v)


def to_plain(obj):
    if isinstance(obj, libconf.AttrDict):
        return {k: to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (tuple, list)):
        return [to_plain(v) for v in obj]
    return _wrap_scalar(obj)


def to_libconf(obj):
    if isinstance(obj, dict):
        if obj.get("__scalar__"):
            return _unwrap_scalar(obj)
        d = libconf.AttrDict()
        for k, v in obj.items():
            d[k] = to_libconf(v)
        return d
    if isinstance(obj, list):
        return tuple(to_libconf(v) for v in obj)
    return obj


def parse_text(text):
    """Returns plain dict, or raises libconf.ConfigParseError on bad syntax."""
    return to_plain(libconf.loads(text))


_STRING = re.compile(r'"(?:\\.|[^"\\])*"')
_COMMENT = re.compile(r"#|//|/\*")


def split_comments(text):
    """(header, has_other_comments). libconf drops comments when it rewrites a
    file, so the leading comment block is carried over by hand; comments
    anywhere else can only be preserved by keeping a copy of the original."""
    lines = text.splitlines(keepends=True)
    n = 0
    while n < len(lines) and (not lines[n].strip() or lines[n].lstrip().startswith(("#", "//"))):
        n += 1
    header = "".join(lines[:n])
    rest = _STRING.sub('""', "".join(lines[n:]))
    return (header if header.strip() else ""), bool(_COMMENT.search(rest))


def dump_text(data):
    """data: plain dict (with wrapped scalar leaves) -> libconfig text."""
    return libconf.dumps(to_libconf(data))


# What a fresh install and every new config start with: the 2 m amateur band
# in FM, since that's what this app is for (upstream's examples are airband AM).
# 145.500 MHz is the usual FM simplex calling frequency; the dongle is tuned
# 0.5 MHz below it so the channel stays clear of the RTL-SDR's DC spike.
STARTER_FREQ_MHZ = 145.500
STARTER_CENTER_MHZ = 145.000


def starter_config_text(recordings_dir):
    freq = f"{STARTER_FREQ_MHZ:.3f}"
    directory = recordings_dir.rstrip("/\\") + "/" + freq
    quoted_dir = json.dumps(directory)  # libconfig strings escape \ and " the same way JSON does
    return f"""# Frequency Recorder starter config: one RTL-SDR on the 2 m amateur band, FM voice.
# Edit it in the Frequencies tab. localtime = true names recordings by this
# computer's clock instead of UTC.

localtime = true;

devices:
({{
  type = "rtlsdr";
  index = 0;
  gain = 30;
  centerfreq = {STARTER_CENTER_MHZ:.3f};
  correction = 0;
  channels:
  (
    {{
      label = "2m FM calling";
      freq = {freq};
      modulation = "nfm";
      outputs: (
        {{
          type = "file";
          directory = {quoted_dir};
          filename_template = "{freq}_2m_FM_calling";
          dated_subdirectories = true;
          split_on_transmission = true;
          split_tx_drop_shorter_than = 0.3;
        }}
      );
    }}
  );
}});
"""
