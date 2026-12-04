# C / C++ Basic-Block Instrumenter & Siemens / SIR Benchmark Suite Runner

[![Version](https://img.shields.io/badge/version-1.2.0-blue.svg)](file:///D:/personal/instrumenter/VERSION)
[![Changelog](https://img.shields.io/badge/changelog-available-green.svg)](file:///D:/personal/instrumenter/CHANGELOG.md)

این ریپازیتوری شامل ابزار اینسترومنت کردن کدهای C/C++ بر پایه نقاط پایه‌ای کنترل جریان (Basic Blocks) و ابزارهای اجرای دسته‌ای، آزمون و استخراج دیتاست‌های ردگیری مسیر (Execution Traces) برای بنچ‌مارک‌های **Siemens** (`printtokens`, `printtokens2`, `replace`, `schedule`, `schedule2`, `tcas`, `totinfo`) و برنامه‌های بزرگ‌تر **SIR** (`space`, `gzip`, `grep`, `sed`, `flex` — شامل پروژه‌های چندفایله) است.

---

## ۱. ساختار دایرکتوری بهینه‌شده در `output/siemens`

پس از اجرای اینسترومنت دسته‌ای، هر برنامه در `output/siemens/<repo>/` بدون کپی‌برداری دوگانه و بدون کپی کردن `inputs/` و `testplans.alt/` سازمان‌دهی می‌شود:

- **`orig/`**: نسخه سالم و بدون خطا (Error-Free) اینسترومنت‌شده به همراه فایل باینری کامپایل‌شده (`<stem>.exe`) و فایل‌های هدر (`*.h`).
- **`v1..vN/`**: نسخه‌های خطادار (Buggy Versions) اینسترومنت‌شده به همراه فایل‌های باینری کامپایل‌شده (`<stem>.exe`).
- فایل‌های `universe` و `inputs/` مستقیماً از `input/siemens/<repo>/` خوانده می‌شوند.

---

## ۲. دستورات اجرا

### الف) اینسترومنت دسته‌ای تمام برنامه‌ها:
```bash
python batch_instrument.py
```
تمام ۱۳۹ نسخه اینسترومنت شده و با کامپایلر GCC کامپایل می‌شوند. گزارش خلاصه در `output/siemens/instrumentation_summary.json` ذخیره می‌گردد.

### ب) اجرای سناریوهای تست و تولید دیتاست:
```bash
# اجرای یک نسخه مشخص (مثلاً tcas نسخه v1 روی تمام تست‌های universe):
python run_test_scenarios.py --repo tcas --version v1

# اجرای با محدودیت تعداد تست (مثلاً ۵۰ تست اول):
python run_test_scenarios.py --repo schedule --version v3 --max-tests 50

# اجرای تمام نسخه‌های یک برنامه:
python run_test_scenarios.py --repo schedule --version all

# اجرای ۷ برنامه‌ی کلاسیک Siemens به‌صورت موازی با ۸ پردازه:
python run_test_scenarios.py --repo all --version all -j 8

# کلیدواژه‌ها: all = ۷ برنامه‌ی Siemens، sir = space/gzip/grep/sed/flex، everything = هر دو.
# برنامه‌هایی که با کلیدواژه انتخاب شده‌اند و ورودی ندارند با [WARN] رد می‌شوند؛
# برنامه‌ای که صریحاً نام برده شود و نسخه‌ای نداشته باشد، کد خروج غیرصفر می‌دهد.
python run_test_scenarios.py --repo everything --version all -j 8

# یا اجرای یکی از برنامه‌های SIR (مثل space، gzip، grep، sed، flex):
python batch_instrument.py --repos space gzip grep sed flex
python run_test_scenarios.py --repo grep --version all -j 8
```

---

## ۳. ساختار خروجی (`efl-dataset-v3`)

هر نسخه خطادار یک پوشه efl-dataset-v3 در مسیر `output/results/<suite>/<repo>/<version>/full/` است (`suite` برابر `siemens` یا `sir`). مشخصات کامل در `DATASET_FORMAT_README.md` آمده و `dataset_v3.py` خواننده، اعتبارسنج و نویسنده مرجع است (کپی بدون تغییر از defects4j_instrumenter). نسخه v2 دیگر تولید نمی‌شود.

- **`manifest.json`**: هویت نسخه، شمارش‌ها، SHA-256 همه فایل‌ها و (کلید `inputs`) SHA-256 فایل‌های ورودی بنچمارک.
- **`traces.bin.zst`**: مسیرهای اجرای یکتا (هر مسیر تکراری یک بار).
- **`tests.tsv.zst`**: همه تست‌ها به ترتیب فایل universe با وضعیت، `cc`، شماره مسیر و محل‌های خطای اجراشده.
- **`source_map.tsv.zst`**: نگاشت هر نقطه به فایل، خط، ستون، تابع و نوع گره AST.
- **`fault.json`**: محل‌های خطا (یک محل برای هر hunk تغییر) و نقاط نگاشت‌شده آن‌ها.

فایل ورودی گمشده (مثلاً stdin یک تست) خطای قطعی است و اجرا متوقف می‌شود. اعتبارسنجی:

```bash
python dataset_v3.py output/results/siemens/*/v*/full
```

---

## ۵. نسخه و تاریخچه تغییرات (Versioning & Changelog)

شماره نسخه این ابزار به‌صورت متمرکز در فایل [VERSION](file:///D:/personal/instrumenter/VERSION) نگهداری می‌شود و تمامی ابزارها (`instrumenter.py`, `batch_instrument.py`, `run_test_scenarios.py`) و بیلد باینری PyInstaller مستقیماً از آن رفرنس می‌گیرند.

- **نسخه فعلی:** `1.2.0`
- **تاریخچه کامل تغییرات:** [CHANGELOG.md](file:///D:/personal/instrumenter/CHANGELOG.md)

