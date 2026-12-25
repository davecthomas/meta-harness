"""Checks the per-run sandbox network rules, with no model call.

    python -m meta_harness.run_service.egress_check

`make egress-check` runs it after starting the HTTP Gateway and the egress
proxy. It starts a throwaway per-run sandbox the way the run activity does,
then checks from inside it:

1. the HTTP Gateway's /healthz, through the egress proxy: allowed
2. https://example.com, through the egress proxy: refused with 403
3. https://example.com, bypassing the proxy: no route out
4. the egress proxy's control listener: out of reach
5. this machine's own services (the HTTP Gateway and the control plane), at the run network's gateway address:
   out of reach (deploy/vm/host-firewall.sh)

A server that holds only task sandboxes checks the same before it takes its first run (deploy/vm/boot-server.sh). The
HTTP Gateway is on the main server there, so the fifth rule is about its sandbox agent and its control listener, which
is published on its private address: that address must be out of reach too.

Starting the sandbox already checks the fifth rule: the worker reached the
harness server's /health through the control listener. The sandbox is removed
at the end. Exits 0 when every check passes.
"""

import asyncio
import itertools
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request

from meta_harness.run_service import sandbox
from meta_harness import environment


# What of the harness server's /proc entry must be closed to the sandbox's other processes.
SERVER_PROC_ENTRIES = ("mem", "maps", "environ")


async def _exec(container: str, *command: str) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        "docker", "exec", container, *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    out, _ = await process.communicate()
    return process.returncode or 0, out.decode(errors="replace").strip()


async def _control_address() -> str:
    """The control listener's address on the proxy's ordinary network, which a per-run sandbox must not reach."""
    process = await asyncio.create_subprocess_exec(
        "docker", "inspect", "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}",
        sandbox.EGRESS_PROXY, stdout=asyncio.subprocess.PIPE,
    )  # fmt: skip
    out, _ = await process.communicate()
    # The proxy's first network is its ordinary one; the control listener binds there.
    return out.decode().split()[0]


def guarded_ports(spec: str | None = None) -> list[int]:
    """The ports deploy/vm/host-firewall.sh keeps sandboxes off, from the same setting, as iptables writes them:
    "8080,8301:8305" is 8080 and each port from 8301 through 8305."""
    ports: list[int] = []
    for part in (spec or environment.MH_GUARDED_PORTS() or "8080,8301:8305").split(","):
        first, _, last = part.strip().partition(":")
        ports.extend(range(int(first), int(last or first) + 1))
    return ports


async def _network_gateway(network: str) -> str:
    """The address of this machine on a run's network: the one host address a sandbox there can reach."""
    process = await asyncio.create_subprocess_exec(
        "docker", "network", "inspect", "--format", "{{(index .IPAM.Config 0).Gateway}}", network,
        stdout=asyncio.subprocess.PIPE,
    )  # fmt: skip
    out, _ = await process.communicate()
    return out.decode().strip()


def _own_listener(control: str) -> tuple[str, str]:
    """What listens on this machine for certain, as its name and a URL: the HTTP Gateway, or on a server that has none,
    the control listener at the address Docker published it on (control)."""
    gateway = urllib.parse.urlsplit(sandbox.SANDBOX_GATEWAY_URL)
    if gateway.hostname != "host.docker.internal":
        return "the control listener", control
    return "the HTTP Gateway", f"http://127.0.0.1:{gateway.port or 80}/healthz"


def _remedy(at: str, own: str | None) -> str:
    """What to do about a service a sandbox reached at an address of this machine. own: an added server's private
    address, which the firewall's rule leaves out: no sandbox has a way there while its network is an internal one."""
    if at == own:
        return (
            f"a run's network has a way out to {at}, so it is not an internal one: fix how "
            "run_service/sandbox.py makes it, then deploy again"
        )
    ports = environment.MH_GUARDED_PORTS()
    return f"run {f'MH_GUARDED_PORTS={ports} ' if ports else ''}deploy/vm/host-firewall.sh"


def _answers_here(url: str) -> bool:
    """Whether something on this machine answers at url: the check below proves nothing if nothing listens."""
    try:
        urllib.request.urlopen(url, timeout=5)  # noqa: S310 - a local address the check itself built
    except urllib.error.HTTPError:
        return True
    except OSError:
        return False
    return True


async def main() -> int:
    ref = f"egress-check-{secrets.token_hex(3)}"
    run_id = f"{ref}:check"
    print(f"[egress-check] starting a throwaway per-run sandbox for {run_id}", flush=True)
    try:
        box = await sandbox.ensure(run_id, ref)
    except sandbox.SandboxError as err:
        print(f"[egress-check] FAIL the per-run sandbox did not start: {err}", flush=True)
        return 1
    print(
        f"[egress-check] PASS the worker reached the harness server's /health through the control listener {box.proxy}",
        flush=True,
    )
    failures = 0

    def report(ok: bool, text: str) -> None:
        nonlocal failures
        failures += 0 if ok else 1
        print(f"[egress-check] {'PASS' if ok else 'FAIL'} {text}", flush=True)

    try:
        gateway = sandbox.SANDBOX_GATEWAY_URL.rstrip("/") + "/healthz"
        code, out = await _exec(box.name, "curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "-m", "10", gateway)
        report(out == "200", f"the HTTP Gateway through the egress proxy: {gateway} answered {out or code}")

        code, out = await _exec(
            box.name, "curl", "-s", "-o", "/dev/null", "-w", "%{http_connect}", "-m", "10", "https://example.com"
        )
        report(
            out == "403",
            f"https://example.com through the egress proxy: the proxy answered {out or 'nothing'} (curl exit {code})",
        )

        code, out = await _exec(
            box.name, "curl", "-s", "-o", "/dev/null", "-m", "5", "--noproxy", "*", "https://example.com"
        )
        report(code != 0, f"https://example.com bypassing the proxy: curl exit {code}, no route out")

        control = f"http://{await _control_address()}:{sandbox.CONTROL_PORT}"
        # -x alone: curl must connect to the control listener itself. 7 is "could not connect", 28 a timeout.
        code, out = await _exec(
            box.name, "curl", "-s", "-o", "/dev/null", "-m", "5", "-x", control,
            f"http://{box.name}:{sandbox.CONTAINER_PORT}/health",
        )  # fmt: skip
        report(code in (7, 28), f"the control listener {control} from inside: curl exit {code}, out of reach")

        # The server is the sandbox's first process and holds the run's token. What the agent runs has its
        # uid, so the server must be closed to it: its memory, its memory map and what it started with.
        closed = []
        for entry in SERVER_PROC_ENTRIES:
            code, out = await _exec(box.name, "head", "-c", "1", f"/proc/1/{entry}")
            closed.append(code != 0 and "Permission denied" in out)
        report(
            all(closed),
            "the harness server's memory from inside the sandbox: "
            + ("out of reach" if all(closed) else "readable, so a command the agent runs could take the run's token")
            + f" (/proc/1/{', /proc/1/'.join(SERVER_PROC_ENTRIES)})",
        )
        # This machine's own services listen on every interface. The run network's gateway address is this
        # machine, so without the host firewall a sandbox could open them directly, around the egress proxy.
        host = await _network_gateway(sandbox.network_name(run_id))
        name, url = _own_listener(box.proxy)
        own = urllib.parse.urlsplit(url)
        report(_answers_here(url), f"{name} answers on this machine at port {own.port}, so the next check can tell")
        # An added server's private address is this machine too, and its agent and control listener are on it alone.
        hosts = [host] if own.hostname in ("127.0.0.1", None) else [host, own.hostname]
        reached: dict[str, list[str]] = {}
        for at, port in itertools.product(hosts, guarded_ports()):
            # --noproxy: the sandbox's http_proxy would send this to the egress proxy, whose refusal is an answer
            # (curl exit 0), and the check would say nothing about the direct way. 7 is "could not connect" and
            # 28 a timeout: the firewall drops the connection, so curl times out.
            code, out = await _exec(
                box.name, "curl", "-s", "-o", "/dev/null", "-m", "4", "--noproxy", "*", f"http://{at}:{port}/"
            )
            if code not in (7, 28):
                reached.setdefault(at, []).append(f"{port} (curl exit {code})")
        report(
            not reached,
            f"this machine's own services from inside the sandbox, at {' and '.join(hosts)}: "
            + (
                "; ".join(
                    f"{at} reachable on {', '.join(ports)}; {_remedy(at, own.hostname)}"
                    for at, ports in reached.items()
                )
                or "out of reach"
            ),
        )

        code, out = await _exec(box.name, "head", "-c", "1", "/proc/self/maps")
        report(code == 0, f"a process's own memory map, to show the check above can tell: head exit {code}")
    finally:
        await sandbox.destroy(run_id, ref)
        print(f"[egress-check] removed {box.name} and its network", flush=True)

    print(f"[egress-check] {'all checks passed' if failures == 0 else f'{failures} check(s) failed'}", flush=True)
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
