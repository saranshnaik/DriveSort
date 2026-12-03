"""Shared config loading for DriveSort scripts.

The rules file is the single source of configuration (accounts, protected folders, rules...).
All outputs (inventory/, report/, plan.csv, moves.log, undo.ps1) are written next to the rules
file, so personal data can live in a folder separate from the code.
"""
import argparse
import pathlib
import sys

import yaml


def arg_parser(description):
    ap = argparse.ArgumentParser(description=description, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rules", default="rules.yaml",
                    help="rules file (default: rules.yaml in the current folder). "
                         "Outputs are written in the same folder as this file.")
    return ap


def load(rules_path):
    """Return (config dict, data folder)."""
    p = pathlib.Path(rules_path).resolve()
    if not p.exists():
        sys.exit(f"Rules file not found: {p}\n"
                 f"Copy rules.example.yaml to rules.yaml, edit it, and try again.")
    cfg = yaml.safe_load(p.read_text(encoding="utf-8"))
    for key in ("accounts", "protected", "review", "sources"):
        if key not in cfg:
            sys.exit(f"{p}: missing required key '{key}' (see rules.example.yaml)")
    return cfg, p.parent


def remotes(cfg):
    """rclone remote names = the keys under `accounts:`."""
    return list(cfg["accounts"])


def inboxes(cfg):
    """Non-root source folders (e.g. _Inbox)."""
    return [s for s in cfg["sources"] if s]
