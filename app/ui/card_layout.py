"""Serializable splitter trees. Leaf values are stable card IDs."""
from uuid import uuid4


def uid():
    return uuid4().hex


def branch(axis, children):
    if len(children) == 1:
        return children[0]
    return {"axis": axis, "children": children, "sizes": [1] * len(children)}


def grid(ids):
    return branch("v", [branch("h", ids[n:n+2]) for n in range(0, len(ids), 2)])


def leaves(tree):
    if isinstance(tree, str):
        return [tree]
    return [leaf for node in tree["children"] for leaf in leaves(node)]


def validate_layout(tree, ids):
    def visit(node, depth):
        if isinstance(node, str):
            return [node]
        if depth > 32 or not isinstance(node, dict) or node.get("axis") not in ("h", "v"):
            raise ValueError("Invalid layout branch")
        children, sizes = node.get("children"), node.get("sizes")
        if (not isinstance(children, list) or not 2 <= len(children) <= 32
                or not isinstance(sizes, list) or len(children) != len(sizes)
                or any(type(n) is not int or not 0 < n < 10000000 for n in sizes)):
            raise ValueError("Invalid splitter sizes")
        return [leaf for child in children for leaf in visit(child, depth + 1)]

    if len(set(ids)) != len(ids) or sorted(visit(tree, 0)) != sorted(ids):
        raise ValueError("Missing or duplicate card IDs")


def replace(tree, replacements):
    if isinstance(tree, str):
        return replacements.get(tree, tree)
    children, weights = [], []
    for node, size in zip(tree["children"], tree["sizes"]):
        child = replace(node, replacements)
        if child is not None:
            children.append(child)
            weights.append(size)
    if len(children) == 1:
        return children[0]
    return dict(axis=tree["axis"], children=children, sizes=weights)


def insert(tree, target, new, side):
    pair = [new, target] if side in ("top", "left") else [target, new]
    return replace(tree, {target: branch("h" if side in ("left", "right") else "v", pair)})


def check_ids(workspaces):
    ids = set()
    for ws in workspaces:
        if not isinstance(ws,dict):
            raise ValueError("Invalid workspace")
        key = ws.get("id")
        if key is not None:
            if not isinstance(key,str) or not 0 < len(key) <= 128 or key in ids:
                raise ValueError("Invalid or duplicate workspace ID")
            ids.add(key)


def check_workspace(ws):
    if not isinstance(ws, dict):
        raise ValueError("Invalid workspace")
    cards = ws.get("panels", [])
    if not isinstance(cards, list) or any(not isinstance(c, dict) for c in cards):
        raise ValueError("Invalid cards")
    if len(cards)>32:
        raise ValueError("Too many cards")
    check_ids(cards)
    if "layout" in ws:
        ids = [c.get("id") for c in cards]
        if not all(isinstance(i, str) and 0 < len(i) <= 128 for i in ids):
            raise ValueError("Invalid card ID")
        validate_layout(ws["layout"], ids)
    for card in cards:
        if not isinstance(card.get("type", "plot"), str):
            raise ValueError("Invalid card type")
        if card.get("type", "").startswith("meter:") or card.get("type") in ("button", "slider", "imu", "accel", "value"):
            from app.ui.components import validate_options
            slots = card.get("bindings", [])
            if (not isinstance(slots, list) or len(slots) > 7
                    or any(type(i) is not int or not -1 <= i < 32 for i in slots)
                    or not isinstance(card.get("options", {}), dict)):
                raise ValueError("Invalid component bindings")
            validate_options(card["type"],card.get("options",{}))
