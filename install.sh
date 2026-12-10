#!/bin/sh
# TRex Traffic Tester installer - see README.md.  Usage: sudo ./install.sh [--help]
cd "$(dirname "$0")" && exec /usr/bin/env python3 ./install.py "$@"
