#!/usr/bin/env python3
"""Build knowledge/capabilities/game_tools.json from runtime catalog and audit."""
import argparse, json, os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import game_capabilities
def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument('--catalog', default=str(ROOT/'knowledge/catalog/buildings.json'))
    p.add_argument('--audit', default=str(ROOT/'knowledge/audit/game_tools.json'))
    p.add_argument('--out', default=str(game_capabilities.DEFAULT_PATH))
    a = p.parse_args(argv)
    catalog = json.loads(Path(a.catalog).read_text(encoding='utf-8'))
    audit = json.loads(Path(a.audit).read_text(encoding='utf-8'))
    import mcp_server
    report = game_capabilities.build_catalog(catalog, audit, [t['name'] for t in mcp_server.TOOLS])
    out = Path(a.out); out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(report['summary'], ensure_ascii=False))
if __name__ == '__main__': main()
