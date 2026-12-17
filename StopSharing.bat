@echo off
cd /d "%~dp0"
if not exist ".cache\public" mkdir ".cache\public"
type nul > ".cache\public\stop"
echo Website sharing will stop shortly. Dify remains running.
pause
