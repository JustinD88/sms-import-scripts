import csv
import psycopg2
from psycopg2.extras import execute_values
from datetime import datetime

# --- Configuration ---
DB_HOST = ''
DB_PORT = 5432
DB_NAME = ''
DB_USER = ''
DB_PASSWORD = ''
CSV_FILE = ''



def build_phone_to_customer_mapping(cur, phones):
    if not phones:
        return {}

    phone_list = list(phones)

    # --- Priority 1: Customer with an active advance ---
    cur.execute("""
        SELECT DISTINCT ON (rp.phone_sanitized)
            rp.phone_sanitized,
            rp.id,
            fc.id
        FROM flash_customer fc
        JOIN res_partner rp ON rp.id = fc.partner_id
        JOIN flash_advance adv ON adv.customer_id = fc.id
        WHERE rp.phone_sanitized = ANY(%s)
          AND adv.status != 'paid_off'
        ORDER BY rp.phone_sanitized, fc.id
    """, (phone_list,))
    mapping = {row[0]: {'partner_id': row[1], 'customer_id': row[2]} for row in cur.fetchall()}

    remaining = [p for p in phone_list if p not in mapping]
    if not remaining:
        return mapping

    # --- Priority 2: Customer with the most recent application ---
    cur.execute("""
        SELECT DISTINCT ON (rp.phone_sanitized)
            rp.phone_sanitized,
            rp.id,
            fc.id
        FROM flash_customer fc
        JOIN res_partner rp ON rp.id = fc.partner_id
        JOIN flash_application app ON app.customer_id = fc.id
        WHERE rp.phone_sanitized = ANY(%s)
        ORDER BY rp.phone_sanitized, app.create_date DESC
    """, (remaining,))
    for row in cur.fetchall():
        mapping[row[0]] = {'partner_id': row[1], 'customer_id': row[2]}

    remaining = [p for p in remaining if p not in mapping]
    if not remaining:
        return mapping

    # --- Priority 3: Most recently created customer ---
    cur.execute("""
        SELECT DISTINCT ON (rp.phone_sanitized)
            rp.phone_sanitized,
            rp.id,
            fc.id
        FROM flash_customer fc
        JOIN res_partner rp ON rp.id = fc.partner_id
        WHERE rp.phone_sanitized = ANY(%s)
        ORDER BY rp.phone_sanitized, fc.create_date DESC
    """, (remaining,))
    for row in cur.fetchall():
        mapping[row[0]] = {'partner_id': row[1], 'customer_id': row[2]}

    return mapping


def import_sms(cur, dry_run=True):
    imported = 0
    unmatched = 0
    skipped = 0

    # --- Read CSV and collect unique phone numbers first ---
    rows = []
    unique_phones = set()
    
    bad_rows = 0
    with open(CSV_FILE, newline='', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            try:
                to = row.get('to', '').strip()
                from_ = row.get('from', '').strip()
                direction = row.get('direction')
                customer_phone = to if direction == 'outgoing' else from_
                row['_customer_phone'] = customer_phone
                unique_phones.add(customer_phone)
                rows.append(row)
            except Exception as e:
                bad_rows += 1
                print(f"Skipping row {row} because {str(e)}")


    print(f"Read {len(rows)} messages with {len(unique_phones)} unique phone numbers.")
    # --- Build phone -> partner_id mapping in bulk ---
    phone_mapping = build_phone_to_customer_mapping(cur, unique_phones)
    print(f"Resolved {len(phone_mapping)} phone numbers to customers.")
    print(f"Skipped over {bad_rows} bad rows")

    values = []
    # sids = []
    for i, row in enumerate(rows, start=1):
        try:
            body = row.get('body', '').strip()
            status = 'delivered' if row['direction'] == 'outgoing' else 'received'#Openphone dosn't provide status, assume
            customer_phone = row['_customer_phone']
            partner_id = phone_mapping.get(customer_phone, {}).get('partner_id', None)
            customer_id = phone_mapping.get(customer_phone, {}).get('customer_id', None)
            date = row['createdAt']
            formatted_date = datetime.strptime(date, '%Y-%m-%dT%H:%M:%S.%fZ').strftime('%Y-%m-%d %H:%M:%S')
        except Exception as e:
            print(f"Skipped row due to {str(e)}")
            bad_rows += 1
        # sid = row.get('SID', '').strip()
        # sids.append(sid)

        if partner_id is None:
            print(f"[Row {i}] No customer found for '{customer_phone}' — inserting without partner.")
            unmatched += 1

        if dry_run:
            print(f"[Row {i}] DRY RUN — would insert: body='{body[:30]}...', number='{customer_phone}', state='{status}', partner_id={partner_id}, customer_id={customer_id}, create_date={formatted_date}, sent_date={formatted_date}")
        else:
            values.append((body, customer_phone, status, partner_id, customer_id, formatted_date, formatted_date, 1))

    if not dry_run:
        try:
            execute_values(cur, """
                INSERT INTO sms_sms (body, number, state, partner_id, customer_id, create_date, sent_date, create_uid)
                VALUES %s
            """, values)
            imported = len(values)
        except Exception as e:
            print(f"Bulk insert failed: {e}")
            skipped = len(values)

    print(f"\nDone. Imported: {imported} | Unmatched (no customer): {unmatched} | Errored/skipped: {skipped + bad_rows}")


if __name__ == '__main__':
    conn = psycopg2.connect(
        host=DB_HOST,
        port=DB_PORT,
        dbname=DB_NAME,
        user=DB_USER,
        password=DB_PASSWORD,
    )

    try:
        with conn:
            with conn.cursor() as cur:
                import_sms(cur, dry_run=False)
    finally:
        conn.close()