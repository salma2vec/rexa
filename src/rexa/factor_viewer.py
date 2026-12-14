"""Offline, escaped resource-factor inspector for verified compositions."""
from html import escape
from pathlib import Path


def write_factor_viewer(instance, certificate, report, destination):
    from .compose_verify import verify_composition
    checked = verify_composition(instance, certificate)
    if not checked["valid"] or report != checked:
        raise ValueError("factor inspector requires matching independent verification")
    sections = []
    for i, entry in enumerate(certificate["factors"]):
        proof = entry["certificate"]
        fields = {"Hosts": ", ".join(instance.hosts[h].id for h in entry["hosts"]),
                  "Workloads": ", ".join(instance.workloads[w].id for w in entry["workloads"]),
                  "Resource pools": ", ".join(instance.pools[p].id for p in entry["pools"]) or "None",
                  "Local proof": proof["kind"] if proof else "Not needed for this obstruction",
                  "Local level": str(proof.get("level", "all finite levels")) if proof else "Not solved"}
        body = "".join(f"<dt>{escape(k)}</dt><dd>{escape(v)}</dd>" for k, v in fields.items())
        sections.append(f"<details open><summary>Factor {i+1}</summary><dl>{body}</dl></details>")
    title = escape(instance.name)
    html = f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Rexa | {title}</title><style>body{{max-width:850px;margin:3rem auto;padding:0 1rem;font:16px system-ui;color:#172a35;background:#f6f5ef}}details{{padding:1rem;margin:1rem 0;border:1px solid #aac0bf;border-radius:8px}}summary{{font-weight:600}}dt{{font-size:.8rem;color:#465b65;margin-top:.7rem}}dd{{margin:.2rem 0;overflow-wrap:anywhere}}code{{overflow-wrap:anywhere}}</style>
<h1>{title}</h1><p>{len(sections)} resource factors; {escape(certificate["kind"])} independently verified.</p>
<p>Eligible hosts are disjoint and every shared pool stays within one factor. This inspector shows the decomposition; it does not enumerate the global graph.</p>
<p>Exact level: {escape(str(checked['level']))}; checked local state entries: {checked['checked_states']}.</p>
{''.join(sections)}<p>Instance fingerprint: <code>{instance.fingerprint()}</code></p></html>'''
    Path(destination).write_text(html)
