import pytest

from core.text_contacts import ContactStore, capture_candidates, redact_phones


def test_capture_keeps_the_applicant_phone_without_the_office_number(tmp_path):
    store = ContactStore(tmp_path / 'contacts.sqlite3')
    document = ('اسم صاحب الطلب: سامر فاضل كريم\n'
                'رقم الهاتف: +٩٦٤ (٠) ٧٨٠ ٠٠٠ ٠٠٠٠\n'
                'هاتف مكتب النائب: 07700000000')
    assert store.capture([('طلب افتراضي.pdf', document)]) == 1
    entry, = ContactStore(store.path).entries()
    assert (entry.name, entry.phone, entry.pending) == ('سامر فاضل كريم', '07800000000', False)
    assert store.capture([('طلب آخر.pdf', 'اسم صاحب الطلب: سامر فاضل كريم\n۰۷۸۰۰۰۰۰۰۰۰')]) == 0
    assert len(store.entries()) == 1


def test_multiple_possible_phones_are_saved_without_guessing_and_can_be_resolved(tmp_path):
    store = ContactStore(tmp_path / 'contacts.sqlite3')
    document = ('اسم مقدمة الطلب: مريم عادل حسن\n'
                'هاتف: 07700000000\nهاتف: 07800000000')
    assert store.capture([('معاملة افتراضية.png', document)]) == 2
    entries = store.entries()
    assert all(entry.pending and not entry.name for entry in entries)
    assert store.resolve(entries[0].id, 'مريم عادل حسن')
    assert store.capture([('معاملة افتراضية.png', document)]) == 0
    assert store.remove(entries[1].id)
    entry, = store.entries()
    assert not entry.pending and entry.name == 'مريم عادل حسن'


def test_capture_does_not_pair_a_phone_with_a_name_on_a_different_page():
    document = ('اسم صاحب الطلب: سامر فاضل كريم\n'
                '——— الصفحة 2 ———\nرقم الهاتف: 07800000000')
    assert list(capture_candidates(document)) == [('', '07800000000')]


def test_distinct_applicants_with_shared_phone_remain_separate(tmp_path):
    store = ContactStore(tmp_path / 'contacts.sqlite3')
    document = ('اسم صاحب الطلب: سامر فاضل كريم\nهاتف: 07800000000\n'
                '——— الصفحة 2 ———\n'
                'اسم صاحبة الطلب: مريم عادل حسن\nهاتف: 07800000000')
    assert store.capture([('طلبات مختلفة.pdf', document)]) == 2
    assert {entry.name for entry in store.entries()} == {'سامر فاضل كريم', 'مريم عادل حسن'}


def test_redaction_preserves_the_reference_number_and_original_line_breaks():
    document = 'العدد: ١٢٣٤\r\nهاتف مقدم الطلب: ٠٧٨٠ـ٠٠٠ـ٠٠٠٠\nرقم الهاتف:\n1234567'
    assert redact_phones(document) == 'العدد: ١٢٣٤\r\nهاتف مقدم الطلب: \nرقم الهاتف:\n'


def test_two_explicit_shared_numbers_on_one_page_and_office_number(tmp_path):
    store = ContactStore(tmp_path / 'contacts.sqlite3')
    data = ('الاسم: محمد مثال علي هاتف المكتب: 07700000000 هاتف: 07800000000\n'
            'الاسم: مريم مثال سالم هاتف: 07800000000')
    assert store.capture([('page.png', data)]) == 2
    assert {(entry.name, entry.phone) for entry in store.entries()} == {
        ('محمد مثال علي', '07800000000'), ('مريم مثال سالم', '07800000000'),
    }
    assert store.capture([('page.png', data)]) == 0


def test_redacts_split_number_only_under_phone_label():
    source = 'الهاتف: ٠٧٨٠/١٢٣/٤٥٦٧\nرقم الكتاب: ٠٧٨٠/١٢٣/٤٥٦٧'
    assert redact_phones(source) == 'الهاتف: \nرقم الكتاب: ٠٧٨٠/١٢٣/٤٥٦٧'


@pytest.mark.parametrize('source', [
    'نرافق الطلب المقدم من قبل الطالبة (مريم عادل حسن)، والتي تروم الموافقة.\nهاتف: 07800000000',
    'نرافق الطلب المقدم من قبل\nالطالبة (مريم عادل حسن)\nهاتف: 07800000000',
    'اسم مقدمة المعاملة مريم عادل حسن\nرقم الهاتف: 07800000000',
    'مقدمة الطلب مريم عادل حسن\nرقم الهاتف: 07800000000',
    'الاسم: (مريم عادل حسن / مدرسة المثال)\nهاتف: 07800000000',
    'أنا المهندسة (مريم عادل حسن) وأطلب نقلي.\nهاتفي: 07800000000',
    'أنا اسمي مريم عادل حسن وأطلب نقلي.\nهاتفي: 07800000000',
    'الطالبة: (مريم عادل حسن)\nرقم الهاتف: 07800000000',
    'الاسم:\n(مريم عادل حسن)\n07800000000',
])
def test_capture_applicant_with_common_ocr_name_formats(source):
    assert list(capture_candidates(source)) == [('مريم عادل حسن', '07800000000')]


@pytest.mark.parametrize('value', ['\nالموضوع: منح إجازة', 'غير واضح', 'غير مقروء', 'غير معلوم'])
def test_capture_does_not_copy_a_title_or_recipient_into_an_empty_name(value):
    document = f'اسم صاحب الطلب: {value}\nإلى السيد حسين مثال علي\nهاتف: 07800000000'
    assert list(capture_candidates(document)) == [('', '07800000000')]


@pytest.mark.parametrize('statement', [
    'مقدم الطلب للحصول على إجازة',
    'صاحب الطلب متزوج وله أولاد',
    'مقدمة الطلب تعمل مدرسة',
])
def test_capture_does_not_treat_a_statement_as_the_applicant_name(statement):
    document = f'{statement}\nهاتف: 07800000000'
    assert list(capture_candidates(document)) == [('', '07800000000')]


def test_reprocessing_fills_name_of_existing_pending_phone(tmp_path):
    store = ContactStore(tmp_path / 'contacts.sqlite3')
    source = 'طلب.png'
    assert store.capture([(source, 'رقم الهاتف: 07800000000')]) == 1
    assert store.entries()[0].pending
    assert store.capture([(source, 'الطلب المقدم من قبل (مريم عادل حسن)\nهاتف: 07800000000')]) == 1
    assert [(entry.name, entry.phone) for entry in store.entries()] == [('مريم عادل حسن', '07800000000')]
