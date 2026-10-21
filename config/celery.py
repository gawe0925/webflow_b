import os
from celery import Celery

# 設定 Django 預設的設定模組 (改為 config.settings)
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

# 這裡的名稱可以叫 config 或者是你的專案名
app = Celery('config')

# 從 Django 的 settings.py 讀取以 CELERY_ 開頭的設定
app.config_from_object('django.conf:settings', namespace='CELERY')

# 自動去所有已安裝的 app 尋找 tasks.py
app.autodiscover_tasks()