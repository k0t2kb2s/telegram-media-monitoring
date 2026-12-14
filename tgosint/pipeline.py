import argparse
import subprocess
import sys


def commands(args):
    result = []
    if not args.skip_collect:
        result.append([sys.executable, "-m", "tgosint.collect"])
    result.append([sys.executable, "-m", "tgosint.dedup"])

    analyze = [sys.executable, "-m", "tgosint.analyze"]
    if args.dry_run:
        analyze.append("--dry-run")
    elif args.limit is not None:
        analyze.extend(["--limit", str(args.limit)])
    else:
        analyze.append("--confirm-full-run")
    result.append(analyze)

    if not args.dry_run:
        result.append([sys.executable, "-m", "tgosint.aggregate"])
        result.append([sys.executable, "-m", "tgosint.report"])
        result.append([sys.executable, "-m", "tgosint.report_pdf"])
    return result


def run_pipeline(args):
    steps = commands(args)
    for index, command in enumerate(steps, start=1):
        print(f"[{index}/{len(steps)}] {' '.join(command[2:])}", flush=True)
        subprocess.run(command, check=True)


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-collect", action="store_true")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit должен быть больше нуля")
    if args.dry_run and args.limit is not None:
        parser.error("--dry-run и --limit нельзя использовать вместе")
    return args


def main():
    run_pipeline(parse_args())


if __name__ == "__main__":
    main()
