import os
import random
from datetime import datetime
import django

# 1. 設定 Django 環境 (根據你的 config 資料夾與 settings)
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()

# 2. 導入正確的 models
from websterpak.models import Pharmacy, Patient, PatientBatch, Pack

def seed_random_patients():
    # 確保資料庫至少有一個 Pharmacy，否則無法建立 Patient
    pharmacy = Pharmacy.objects.first()
    if not pharmacy:
        print("❌ 錯誤：資料庫中找不到任何 Pharmacy（藥局）實例！請先建立一個 Pharmacy 帳號。")
        return

    print(f"🏢 使用藥局: {pharmacy.pharmacy_name} (Code: {pharmacy.code})")

    # 現有的病人代碼，絕對不能重複
    existing_codes = {"R8", "C8", "G12", "B14", "A19"}
    
    # 同時把資料庫中已經存在的 patient_code 也撈出來加入集合，避免重複報錯
    db_existing_codes = set(Patient.objects.filter(pharmacy=pharmacy).values_list('patient_code', flat=True))
    unique_codes = existing_codes.union(db_existing_codes)

    target_count = 100
    letters = [chr(i) for i in range(ord('A'), ord('Z') + 1)]
    
    generated_count = 0
    print("🚀 開始隨機生成 100 個病人與對應的 Batch 資料...")

    while generated_count < target_count:
        letter = random.choice(letters)
        number = random.randint(1, 50)
        code = f"{letter}{number}"
        
        # 如果代碼已經存在則跳過
        if code in unique_codes:
            continue
        
        unique_codes.add(code)
        
        # 1. 建立 Patient (因為 patient_code 和 has_pak_fee 屬於 Patient 模型)
        patient = Patient.objects.create(
            pharmacy=pharmacy,
            patient_code=code,
            has_pak_fee=True,
            is_active=True
        )

        # 2. 隨機分配 Zone (A, B, C, D) 並對應產生適當的 start_date
        zone_choice = random.choice(['A', 'B', 'C', 'D'])
        base_date = datetime.now()
        
        if zone_choice == 'A':
            day = random.randint(1, 7)
            cycle_week = PatientBatch.CycleWeek.ZONE_A
        elif zone_choice == 'B':
            day = random.randint(8, 14)
            cycle_week = PatientBatch.CycleWeek.ZONE_B
        elif zone_choice == 'C':
            day = random.randint(15, 21)
            cycle_week = PatientBatch.CycleWeek.ZONE_C
        else:
            day = random.randint(22, 28)
            cycle_week = PatientBatch.CycleWeek.ZONE_D
            
        try:
            start_date = base_date.replace(day=day).date()
        except ValueError:
            start_date = base_date.date()

        # 3. 建立 PatientBatch (狀態對應 Status IntegerChoices)
        batch = PatientBatch.objects.create(
            patient=patient,
            week_supply=4,
            cycle_week=cycle_week,
            start_date=start_date,
            notes=f"Auto-generated random patient {code}",
            status=random.randint(2, 6), # 2: TODO, 3: Packing, 4: Pending Check, 5: Rejected, 6: Ready for Docs
            has_invoice=random.choice([True, False]),
            has_reminder=random.choice([True, False]),
            is_account_payment=random.choice([True, False]),
            payment_status=PatientBatch.PaymentStatus.UNPAID
        )

        # 4. 建立對應的 Packs (周包)
        for pack_num in range(1, 3):
            Pack.objects.create(
                batch=batch,
                pack_number=pack_num,
                start_date=start_date,
                is_packed=random.choice([True, False])
            )

        generated_count += 1
        print(f"[{generated_count}/100] 成功生成: Patient {code} -> Batch #{batch.id} (Zone {zone_choice})")

    print("✨ 100 位病人與批次資料全部隨機生成完畢並已寫入資料庫！")

if __name__ == '__main__':
    seed_random_patients()