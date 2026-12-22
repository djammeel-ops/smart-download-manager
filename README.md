# Smart Download Manager (مدير التحميل الذكي)

تطبيق سطح مكتب لنظام Windows بلغة Python لإدارة وتنظيم التحميلات مع دعم التحميل متعدد الأجزاء.

## الميزات
- **تحميل متعدد الأجزاء (Multi-threaded):** تقسيم الملف إلى عدة أجزاء عند دعم الخادم لـ `Accept-Ranges: bytes`.
- **إيقاف مؤقت واستئناف (Pause / Resume):** حفظ التقدم على القرص واستئناف التحميل من آخر نقطة.
- **إدارة قائمة الانتظار:** تحديد الحد الأقصى للتحميلات المتزامنة.
- **دعم الروابط المحمية:** إمكانية لصق أمر `cURL` أو `Cookies` / رؤوس HTTP في نافذة الإضافة.
- **مراقبة الحافظة:** اكتشاف الروابط المنسوخة تلقائياً.
- **واجهة حديثة:** مبنية باستخدام `customtkinter` مع دعم الوضع الداكن والفاتح.

## التشغيل
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```
أو عبر تشغيل `run.bat` مباشرة.

## الاختبارات
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
