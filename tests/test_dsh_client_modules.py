import json

from agentflow.adapters import dsh_client_modules


def test_boot_graph_finds_providers_outside_client_tree(tmp_path, monkeypatch):
    packages = tmp_path / "packages"
    for group, name in (("client", "modules"), ("typert", "registry")):
        package = packages / group / name
        bundle = package / "lib" / "client.browser.js"
        bundle.parent.mkdir(parents=True)
        bundle.write_text("window.__ModuleLoader__.load({})", encoding="utf-8")
        (package / "package.json").write_text(json.dumps({
            "name": f"@deepseek-ai/dsh-{'client-modules' if group == 'client' else 'typert-registry'}",
            "dsh": {"client": {"platform": "web", "immediately": True}},
            "exports": {"./client": {"browser": "./lib/client.browser.js"}},
        }), encoding="utf-8")
    monkeypatch.setattr(dsh_client_modules, "PACKAGES_DIR", packages)
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    monkeypatch.setattr(dsh_client_modules, "AGENTFLOW_PLUGIN_DIR", plugins)

    graph = dsh_client_modules.compose_graph()
    ids = {row["id"] for row in graph["entries"]}
    assert ids == {"@deepseek-ai/dsh-client-modules", "@deepseek-ai/dsh-typert-registry"}
    assert dsh_client_modules.bundle_path("@deepseek-ai/dsh-typert-registry") == (
        packages / "typert" / "registry" / "lib" / "client.browser.js"
    )
    assert dsh_client_modules.bundle_path("@deepseek-ai/dsh-typert-registry", "../index.js") is None
    html = dsh_client_modules.inject_manifest("<html><head></head><body></body></html>", graph)
    assert html.index("window.__ModuleLoader__") < html.index("window.__DSH_BOOT__")
