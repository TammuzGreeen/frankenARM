#!/usr/bin/env python3
"""Package reviewed copy code plus poll evidence; preserve existing mounts/ledger."""
import argparse
import ast
import importlib.util
from pathlib import Path
import shlex
import sys

ROOT = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("paste_base", ROOT / "make_paste_compose.py")
base = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(base)
FOOTER = 'if __name__ == "__main__":\n    raise SystemExit(main())\n'


def core():
    base.embedded_script("uarm_pull_client.py", "uarm-puller")  # pins reviewed digest
    source = (ROOT / "uarm_pull_client.py").read_text()
    if not source.endswith(FOOTER):
        raise ValueError("unexpected reviewed main footer")
    return source[:-len(FOOTER)]


def observer():
    return (ROOT / "voyager_observation.py").read_text()


def live_program():
    return ('print("uarm-puller: COPY enabled; poll evidence enabled; source deletion DISABLED", '
            'flush=True)\n' + core() + observer()
            + '\ninstall_poll_observer(globals())\nraise SystemExit(main())\n')


def render():
    text = base.render()
    old = base.embedded_script("uarm_pull_client.py", "uarm-puller")
    program = live_program().replace("$", "$$")
    new = '    entrypoint: ["python3", "-u", "-c"]\n    command:\n      - |\n' + "".join(
        ("          " + line if line else "") + "\n" for line in program.splitlines())
    if text.count(old) != 1:
        raise ValueError("unexpected embedded command")
    text = text.replace(old, new)
    text = text.replace('PULLER_DRY_RUN: "1"', 'PULLER_DRY_RUN: "0"')
    text = text.replace("# Standalone first dry run: reviewed UARM 9302c91 copy + audit.",
                        "# LIVE COPY: reviewed UARM 9302c91 scanner plus observable polls.")
    text = text.replace('# PULLER_DRY_RUN=1 and CLEANUP_DRY_RUN=1 are literal. Deletion is unavailable.',
                        '# PULLER_DRY_RUN=0, CLEANUP_DRY_RUN=1. SOURCE DELETION IS UNAVAILABLE.')
    text = text.replace("# New volume keys deliberately avoid reusing the old ARM export/ledger.",
                        "# SAME UARM source/state keys as the verified dry run: preserve its ledger.")
    return text


def verifier_program():
    # Include only read-only helpers, not the receipt writer or copy observer.
    source = observer()
    needed = {"CORE_SHA256", "SEASON", "EPISODES", "RECEIPT", "process_stamp",
              "sample", "safe_path", "season_inventory"}
    pieces, found = [], set()
    for node in ast.parse(source).body:
        name = None
        if isinstance(node, ast.FunctionDef):
            name = node.name
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
        if name in needed:
            found.add(name)
            pieces.append(ast.get_source_segment(source, node))
    if found != needed:
        raise ValueError("read-only verifier helper layout changed")
    return "\n\n".join(pieces) + "\n\n" + (ROOT / "verify_voyager.py").read_text()


def verification_command(container):
    source = verifier_program()
    return ("sudo docker exec -i " + shlex.quote(container) + " python3 - <<'UARM_VERIFY'\n"
            + source + "\nUARM_VERIFY\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verification-command", action="store_true")
    parser.add_argument("--container", default="ix-puller-uarm-puller-1")
    args = parser.parse_args()
    sys.stdout.write(verification_command(args.container) if args.verification_command else render())
