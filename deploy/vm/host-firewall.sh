#!/usr/bin/env bash
# Keeps a run's sandbox off this machine's own services (VL-14401).
#
# A sandbox sits on its run's internal Docker network. It has no route off that network, but the network's
# gateway address is this machine, and the services listen on every interface: a sandbox could open the HTTP
# Gateway and the control-plane services directly, around the egress proxy. This drops a new connection to
# those ports that arrives on a Docker bridge addressed to that same bridge's own address, which is the one
# host address a sandbox can reach. The egress proxy is unaffected: it reaches the gateway at the main bridge's
# address (host.docker.internal) from its own network. So are the edge (on the VPC) and local callers
# (127.0.0.1).
#
# Run as root. Safe to run again: the rule is added once.
#   MH_GUARDED_PORTS   the ports, as iptables multiport takes them. The gateway and the services the edge calls.
set -euo pipefail
ports=${MH_GUARDED_PORTS:-8080,8301:8305}
rule=(INPUT -i br-+ -p tcp -m multiport --dports "$ports" -m conntrack --ctstate NEW
  -m addrtype --dst-type LOCAL --limit-iface-in -j DROP)
if iptables -C "${rule[@]}" 2>/dev/null; then
  echo "host firewall: sandboxes already kept off ports $ports"
else
  iptables -I "${rule[@]}"
  echo "host firewall: sandboxes kept off ports $ports"
fi
