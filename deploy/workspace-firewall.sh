#!/bin/sh
# Keeps sandboxes away from this machine and private networks.
# Run as root after Docker starts (rules are lost on reboot). For rootful Docker.
set -eu
rule() { iptables -C "$@" 2>/dev/null || iptables -I "$@"; }
for net in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 100.64.0.0/10; do
    rule DOCKER-USER -i nixws0 -d "$net" -j DROP
done
rule DOCKER-USER -i nixws0 -p tcp --dport 25 -j DROP # no mail from your address
rule INPUT -i nixws0 -j DROP
