@echo off
cd /d C:\Users\ju133\Desktop\マイトレーディングビュー
if exist .env (
    for /f "tokens=*" %%i in (.env) do set %%i
)
python market_watch.py
