"""Business context that was changed in a form, written back into its YAML text. Only the changed entries are
written anew, so comments and the layout of everything else stay."""
import yaml

from semantic.catalog import HEADER, content_end, dump, parse, styled, write


def plain(v):
    """As JSON: every key is text."""
    if isinstance(v, dict):
        return {_name(k): plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [plain(x) for x in v]
    return v if v is None or isinstance(v, (str, int, float)) else str(v)


def _name(k) -> str:
    return k if isinstance(k, str) else {"True": "true", "False": "false", "None": "null"}.get(str(k), str(k))


def adopt(old, new):
    """`new`, which came back as JSON, with the keys and values of `old` (numbers, dates) where nothing was changed."""
    if plain(old) == new:
        return old
    if isinstance(old, dict) and isinstance(new, dict):
        keys = {_name(k): k for k in old}
        return {keys.get(k, k): adopt(old[keys[k]], v) if k in keys else v for k, v in new.items()}
    if isinstance(old, list) and isinstance(new, list):
        return [next((o for o in old if plain(o) == n), n) for n in new]
    return new


def edited(text: str, cat: dict) -> str:
    """`text` with what `cat` says. An unusual layout that cannot be changed in place is written anew."""
    old = parse(text)
    if old == cat:
        return text
    try:
        out = _in_place(text, old, cat)
        if parse(out) == cat:
            return out
    except (ValueError, yaml.YAMLError):
        pass
    return dump(cat)


def _in_place(text: str, old: dict, new: dict) -> str:
    edits: list[tuple[int, int, str]] = []

    def entry(key, value, indent: int) -> str:
        return "\n".join(" " * indent + line if line else line for line in write({key: value}).rstrip("\n").split("\n"))

    def walk(node: yaml.MappingNode, was: dict, now: dict) -> None:
        if len(node.value) != len(was):  # merged or repeated keys
            raise ValueError
        indent = node.value[0][0].start_mark.column
        for (k, v), key in zip(node.value, was):
            if key not in now:
                edits.append((text.rfind("\n", 0, k.start_mark.index) + 1, content_end(v, text) + 1, ""))
            elif was[key] == now[key]:
                continue
            elif isinstance(v, yaml.MappingNode) and not v.flow_style and now[key] and isinstance(now[key], dict):
                walk(v, was[key], now[key])
            else:
                one_line = v.end_mark.line == k.start_mark.line  # what follows on that line is a comment
                edits.append((k.start_mark.index, v.end_mark.index if one_line else content_end(v, text), entry(key, now[key], indent).lstrip()))
        if fresh := [k for k in now if k not in was]:
            end = content_end(node.value[-1][1], text) + 1
            edits.append((end, end, "".join(entry(k, now[k], indent) + "\n" for k in fresh)))

    text = text if text.endswith("\n") else text + "\n"
    walk(yaml.compose(text, Loader=yaml.SafeLoader), old, styled(new))
    out, at = [], 0
    for start, end, by in sorted(edits, key=lambda e: e[0]):
        if start < at:
            raise ValueError
        out += [text[at:start], by]
        at = end
    return "".join([*out, text[at:]])


def comments(text: str) -> list[str]:
    """What a person wrote behind a #, without the explanation at the top."""
    text = text.replace(HEADER, "")
    found, at = [], 0
    for token in yaml.scan(text, Loader=yaml.SafeLoader):
        if isinstance(token, (yaml.ScalarToken, yaml.StreamEndToken)):
            end = token.start_mark.index if isinstance(token, yaml.ScalarToken) else len(text)
            found += [line[line.index("#"):].strip() for line in text[at:end].split("\n") if "#" in line]
            at = token.end_mark.index
    return found
