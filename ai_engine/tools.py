from websterpak.models import PatientBatch, Patient

def search_websterpaks(status_name:str = None, input_patient_code:str = None):
    queryset = PatientBatch.objects.select_related('patient').all()
    if status_name:

        choice_map = {label.lower(): value for value, label in PatientBatch.Status.choices}

        target_int = choice_map.get(status_name.lower(), '')

        if not target_int:
            return f'{status_name} - invalid status'
        else:
            queryset = queryset.filter(status=target_int)

        return [
            {
                "id": batch.id,
                "patient": batch.patient.patient_code,
                "status": batch.get_status_display(),
            }
            for batch in queryset
        ]

    if input_patient_code:

        target_batch = queryset.filter(patient__patient_code__iexact=input_patient_code).first()

        if not target_batch:
            return f"{input_patient_code} - invalid patient_code"
        else:
            return {
                "id": target_batch.id,
                "patient": target_batch.patient.patient_code,
                "status": target_batch.get_status_display(),
            }