@echo off
cd /d "%~dp0"
title Parrot Message Server
py -3 message_server.py || python message_server.py || (echo Python 3 is required. See README.md. & pause)
