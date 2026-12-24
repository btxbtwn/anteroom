"""Run an offline task, test and review. Emit only a reviewed git apply -p2 patch."""

import argparse
import subprocess
import sys
import uuid

IMAGE = (
    "alpine/git@sha256:9715cfe170c5ace9f686bf65e325bca30296b8ad7ba20a910e4db2df17a224d5"
)


def docker(*args, **kwargs):
    return subprocess.run(["docker", *args], check=True, **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    if sys.argv[1:] == ["--prepare"]:
        docker("pull", IMAGE, timeout=180)
        return
    for role in ("worker", "check", "review"):
        parser.add_argument(
            "--" + role, required=True, help="Shell command in a fresh container"
        )
    parser.add_argument("--image", default=IMAGE, help="Local tools image with /bin/sh")
    parser.add_argument("--timeout", type=int, default=300, help="Seconds per stage")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("timeout must be positive")
    archive = subprocess.check_output(["git", "archive", "HEAD"], timeout=60)
    volume = "anteroom-" + uuid.uuid4().hex

    def stage(role, command, data=b""):
        print(f"Running {role}", file=sys.stderr)
        name = volume + "-" + role
        writable = role in ("prepare", "worker")
        options = ["--cap-add=CHOWN"] if role == "prepare" else ["--user=1000:1000"]
        image = IMAGE if role in ("prepare", "diff") else args.image
        # Docker forwards CLI-configured proxies even with networking disabled.
        for name_var in (
            "http_proxy",
            "https_proxy",
            "ftp_proxy",
            "all_proxy",
            "no_proxy",
        ):
            options.extend([f"--env={name_var}=", f"--env={name_var.upper()}="])
        if role == "diff":
            options.extend(["--tmpfs", "/compare/base:rw,mode=1777"])
        try:
            return docker(
                "run",
                "--name",
                name,
                "--rm",
                "-i",
                "--pull=never",
                "--network=none",
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--pids-limit=256",
                "--tmpfs",
                "/tmp:rw,nosuid,nodev",
                *options,
                "-v",
                f"{volume}:/compare/result:{'rw' if writable else 'ro'}",
                "-w",
                "/compare/result",
                "--entrypoint=/bin/sh",
                image,
                "-ec",
                command,
                input=data,
                stdout=subprocess.PIPE if role == "diff" else sys.stderr,
                timeout=args.timeout,
            ).stdout
        except BaseException:
            subprocess.run(
                ["docker", "rm", "-f", name],
                capture_output=True,
                check=False,
                timeout=30,
            )
            raise

    docker("volume", "create", volume, timeout=30, stdout=subprocess.DEVNULL)
    try:
        stage("prepare", "tar xf - && chown -R 1000:1000 .", archive)
        stage("worker", args.worker)
        stage("check", args.check)
        patch = stage(
            "diff",
            "cd /compare; tar xf - -C base; git diff --no-index --binary base result || test $? = 1",
            archive,
        )
        if not patch:
            raise SystemExit("Task produced no changes.")
        stage("review", args.review, patch)
    finally:
        docker("volume", "rm", volume, timeout=30, stdout=subprocess.DEVNULL)
    sys.stdout.buffer.write(patch)


if __name__ == "__main__":
    try:
        main()
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as error:
        sys.exit(f"Task failed ({type(error).__name__}). No patch released.")
