"""Excel export for a reviewed batch."""
from __future__ import annotations
from pathlib import Path
from dataclasses import dataclass
import os, tempfile
from openpyxl import Workbook
from openpyxl.styles import Alignment,Border,Font,PatternFill,Side
from openpyxl.utils import get_column_letter
from . import storage
from .pipeline import clean_filename, count_pages


def source_total(batch):
    if batch['total_pages']:
        return batch['total_pages']
    try:
        if batch['source_path'] and Path(batch['source_path']).exists():
            return count_pages(batch['source_path'])
    except (OSError, RuntimeError, ValueError):
        pass
    return None


@dataclass(frozen=True)
class PageCoverage:
    total: int | None
    read: int
    failed: int
    unseen: int | None

    @property
    def complete(self):
        return self.total is not None and self.read == self.total and not self.failed

    def counts(self):
        return (('صفحات المصدر', self.total), ('قُرئت بنجاح', self.read),
                ('تعثّرت أو تحتاج استكمال القراءة', self.failed), ('بلا محاولة مسجّلة', self.unseen))

    def summary(self):
        return '، '.join(f'{label}: {value if value is not None else "غير معلوم"}'
                         for label, value in self.counts())


def export_batch(batch_id: str, name: str, archive_dir: str, db_path, *, return_coverage=False):
    with storage.connect(db_path) as db:
        db.execute('BEGIN')
        batch=db.execute('SELECT * FROM batches WHERE id=?',(batch_id,)).fetchone()
        if not batch:
            raise ValueError('تعذّر العثور على الدفعة.')
        all_rows=db.execute('SELECT * FROM requests WHERE batch_id=? ORDER BY page_no,rowid',(batch_id,)).fetchall()
        documents=db.execute('SELECT * FROM source_pages WHERE batch_id=? ORDER BY page_no',(batch_id,)).fetchall()
        states=dict(db.execute('SELECT page_no,state FROM page_extractions WHERE batch_id=?',(batch_id,)))
    total=source_total(batch)
    if total is not None and max(states, default=0)>total:
        total=None
    good_count=sum(state=='success' for state in states.values())
    coverage=PageCoverage(total,good_count,len(states)-good_count,total-len(states) if total is not None else None)
    rows=[r for r in all_rows if not r['excluded']]
    present_pages={r['page_no'] for r in rows}
    excluded_pages={r['page_no'] for r in all_rows}-present_pages
    covers=[p for p in documents
            if p['document_kind']=='attachment_cover' and p['page_no'] in present_pages]
    cover_numbers={p['page_no'] for p in covers}
    safe=clean_filename(name)
    folder=Path(archive_dir)/safe
    wb=Workbook(); ws=wb.active; ws.title='الطلبات'; ws.sheet_view.rightToLeft=True; ws.freeze_panes='A2'
    headers=['تسلسل','مَن يخصّه الطلب','الموضوع','الجهة المختصة','ملاحظات',
             'نوع المستهدف','المستفيد المرتبط بالطلب','الصفحة','الجهة المرسلة','الجهة المخاطبة',
             'خلاصة الرد أو الهامش','ممثلو المستفيدين','عمود المستهدف']
    fill=PatternFill('solid',fgColor='19BBBD'); white=Font(name='Segoe UI',bold=True,color='FFFFFF',size=12)
    border=Border(*( [Side(style='thin',color='999999')]*4 ))
    for c,h in enumerate(headers,1):
        cell=ws.cell(1,c,h); cell.fill=fill; cell.font=white; cell.alignment=Alignment(horizontal='center',vertical='center'); cell.border=border
    kept=[r for r in rows if storage.can_export_name(r)
          or (storage.is_general_request(r) and r['page_no'] not in cover_numbers)]
    for n,r in enumerate(kept,1):
        vals=[n,r['person_name'],r['subject'],r['ministry'],r['notes'],
              storage.TARGET_LABELS.get(r['target_type'],''),
              '\n'.join(storage.search_aliases(r)),r['page_no'],r['sender'],r['recipient'],
              r['outcome'],'\n'.join(storage.representative_names(r)),r['target_column']]
        for c,v in enumerate(vals,1):
            cell=ws.cell(n+1,c,v)
            if isinstance(v,str): cell.data_type='s'
            cell.font=Font(name='Segoe UI',size=11); cell.alignment=Alignment(vertical='center',wrap_text=True); cell.border=border
    for i,w in enumerate([8,42,48,30,55,16,36,10,30,30,40,35,25],1): ws.column_dimensions[get_column_letter(i)].width=w
    pending=[r for r in rows if not storage.can_export_name(r) and not storage.is_general_request(r)]
    if pending:
        review=wb.create_sheet('للمراجعة')
        review.sheet_view.rightToLeft=True
        review.freeze_panes='A2'
        review.append(['الصفحة','الموضوع','الجهة المختصة','ملاحظات المراجعة','القراءة المقترحة','الدليل من الصفحة'])
        for cell in review[1]:
            cell.fill=fill
            cell.font=white
        for row in pending:
            review.append([row['page_no'],row['subject'],row['ministry'],row['notes'],
                           row['suggested_name'],'\n'.join(filter(None,[row['name_evidence'],row['role_evidence']]))])
            for cell in review[review.max_row]:
                if isinstance(cell.value,str): cell.data_type='s'
                cell.alignment=Alignment(vertical='center',wrap_text=True)
        for i,width in enumerate([10,48,30,55,34,60],1):
            review.column_dimensions[get_column_letter(i)].width=width
    if covers:
        attachments=wb.create_sheet('المرفقات')
        attachments.sheet_view.rightToLeft=True
        attachments.freeze_panes='A2'
        attachments.append(['صفحة كتاب الإحالة','صفحة القائمة','رقم الكتاب','تاريخ الكتاب','الموضوع','الصورة'])
        for cell in attachments[1]:
            cell.fill=fill
            cell.font=white
        for cover in covers:
            linked=cover['linked_page']
            attachments.append([cover['page_no'],linked if linked and linked not in excluded_pages else '—',cover['document_number'],
                                cover['document_date'],cover['subject'],''])
            for cell in attachments[attachments.max_row]:
                if isinstance(cell.value,str): cell.data_type='s'
                cell.alignment=Alignment(vertical='center',wrap_text=True)
            if cover['attachment_image']:
                link=attachments.cell(attachments.max_row,6)
                link.value='فتح صورة كتاب الإحالة'
                try:
                    link.hyperlink=Path(cover['attachment_image']).resolve().relative_to(folder.resolve()).as_posix()
                except ValueError:
                    link.hyperlink=Path(cover['attachment_image']).resolve().as_uri()
                link.style='Hyperlink'
        for i,width in enumerate([19,20,25,18,55,26],1):
            attachments.column_dimensions[get_column_letter(i)].width=width
    report=wb.create_sheet('حالة الصفحات')
    report.sheet_view.rightToLeft=True
    for label,value in coverage.counts():
        report.append((label,value if value is not None else 'غير معلوم'))
    report.append(())
    report.append(('الصفحة','حالة الاستخراج'))
    for number in (range(1,total+1) if total is not None else sorted(states)):
        state=states.get(number)
        report.append((number, 'قُرئت' if state=='success' else 'تحتاج إعادة المحاولة' if state else 'بلا محاولة مسجّلة'))
    report.column_dimensions['A'].width=34; report.column_dimensions['B'].width=29
    for cell in report[6]:
        cell.fill=fill; cell.font=white
    folder.mkdir(parents=True,exist_ok=True)
    out=folder/(safe+'.xlsx')
    fd,tmp=tempfile.mkstemp(prefix='.excel-',suffix='.xlsx',dir=folder); os.close(fd)
    try:
        wb.save(tmp); os.replace(tmp,out)
    except Exception:
        Path(tmp).unlink(missing_ok=True); raise
    with storage.connect(db_path) as db: db.execute('UPDATE batches SET name=?,excel_path=? WHERE id=?',(safe,str(out),batch_id))
    return (out,coverage) if return_coverage else out
