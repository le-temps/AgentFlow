"""Compose DSH's client plugin graph (window.__DSH_BOOT__) and resolve bundles.

Scans the DeepSeek Harness source checkout for packages carrying a `dsh.client`
declaration plus a built `lib/client.js`, then builds the boot manifest the web
shell parses. Mirrors packages/client/modules/src/index.ts's graphRow() shape.
"""

import hashlib
import json
import os
import re
from functools import lru_cache
from pathlib import Path

DSH_ROOT = Path(os.getenv(
    "DSH_SOURCE_DIR",
    str(Path(__file__).resolve().parents[4] / "vendor" / "deepseek-harness"),
))
PACKAGES_DIR = DSH_ROOT / "packages"
AGENTFLOW_PLUGIN_DIR = Path(__file__).resolve().parent / "dsh_plugins"


def _short_hash(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()[:12]


@lru_cache(maxsize=4)
def _discover(packages_dir: Path, plugin_dir: Path) -> tuple[dict, ...]:
    """Return every client plugin with a web `dsh.client` declaration + built bundle."""
    entries = []
    # The host loader composes its graph from packages across the monorepo.
    # Core providers such as typert live outside packages/client and packages/api.
    package_dirs = [*packages_dir.glob("*/*"), *plugin_dir.iterdir()]
    for pkg_dir in sorted(package_dirs):
        if not pkg_dir.is_dir():
            continue
        manifest = pkg_dir / "package.json"
        if not manifest.is_file():
            continue
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        client = (data.get("dsh") or {}).get("client")
        if not client:
            continue
        platform = client.get("platform", "web")
        if platform != "web":
            continue
        browser_export = (data.get("exports") or {}).get("./client") or {}
        browser_file = browser_export.get("browser") if isinstance(browser_export, dict) else None
        bundle = pkg_dir / browser_file if browser_file else pkg_dir / "lib" / "client.js"
        if not bundle.is_file():
            continue
        entries.append({
            "name": data.get("name", ""),
            "bundle": bundle,
            "inject": client.get("inject") or [],
            "external": client.get("external") or [],
            "immediately": client.get("immediately", False),
        })
    return tuple(entries)


def discover() -> tuple[dict, ...]:
    return _discover(PACKAGES_DIR, AGENTFLOW_PLUGIN_DIR)


_graph_cache: dict = {}


def compose_graph() -> dict:
    entries = discover()
    # Invalidate on bundle mtime/size changes so a DSH rebuild is picked up
    # without re-hashing ~80 bundles on every index request.
    signature = tuple(
        (entry["name"], entry["bundle"].stat().st_mtime_ns, entry["bundle"].stat().st_size)
        for entry in entries
    )
    if _graph_cache.get("signature") == signature:
        return _graph_cache["graph"]
    rows = []
    batches = []
    for entry in entries:
        rev = _short_hash(entry["bundle"].read_bytes())
        url = f"/plugins/??{entry['name']}/client.js&rev={rev}"
        row = {"id": entry["name"], "url": url, "rev": rev,
               "external": entry["external"], "immediately": entry["immediately"]}
        if entry["inject"]:
            row["inject"] = entry["inject"]
        rows.append(row)
        batches.append({"phase": "bootstrap" if entry["name"] == "@deepseek-ai/dsh-client-modules"
                        else "application", "url": url, "rev": rev, "entries": [entry["name"]]})
    graph_rev = _short_hash(json.dumps(rows, sort_keys=True).encode("utf-8"))
    graph = {"rev": graph_rev, "entries": rows, "batches": batches}
    _graph_cache["signature"] = signature
    _graph_cache["graph"] = graph
    return graph


def bundle_path(pkg_name: str, file_name: str = "client.js") -> Path | None:
    """Resolve only declared packages and their built client chunks."""
    if not re.fullmatch(r"client(?:\.[A-Za-z0-9][A-Za-z0-9._-]*)?\.js", file_name):
        return None
    for entry in discover():
        if entry["name"] == pkg_name:
            path = entry["bundle"] if file_name == "client.js" else entry["bundle"].parent / file_name
            return path if path.is_file() else None
    return None


def inject_manifest(html: str, graph: dict) -> str:
    payload = json.dumps(graph, ensure_ascii=False).replace("<", "\\u003c")
    queue = """<script>(()=>{
const pendingQueue=[];
window.__ModuleLoader__={mode:'queue',pendingQueue,
load(registration){pendingQueue.push(registration)},
create(options){
  if(this.mode!=='queue')throw new Error('client-modules: loader already booted');
  const index=pendingQueue.findIndex(item=>item.id==='@deepseek-ai/dsh-client-modules');
  if(index<0)throw new Error('client-modules: modules bootstrap bundle was not preloaded');
  const registration=pendingQueue.splice(index,1)[0];
  const exports=registration.factory(specifier=>{throw new Error('client-modules: bootstrap external '+specifier)});
  if(!exports||typeof exports.createClientModuleSystem!=='function')
    throw new Error('client-modules: invalid modules bootstrap bundle');
  return exports.createClientModuleSystem(this,{id:registration.id,exports},options);
}};
})()</script>"""
    bootstrap = "".join(f'<script src="{batch["url"]}"></script>' for batch in graph["batches"]
                        if batch["phase"] == "bootstrap")
    script = queue + bootstrap + f"<script>window.__DSH_BOOT__ = {payload}</script>"
    head = html.find("<head>")
    if head != -1:
        return html[:head + 6] + script + html[head + 6:]
    return script + html
