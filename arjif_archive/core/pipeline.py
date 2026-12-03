"""Streaming page preparation, extraction and named image archival."""
from __future__ import annotations
import concurrent.futures, hashlib, os, re, shutil, time, unicodedata
from collections import deque
from contextlib import contextmanager, nullcontext
from pathlib import Path
from stat import S_ISREG
from tempfile import TemporaryDirectory, mkstemp
import pymupdf as fitz
from PIL import Image
from . import provider_http, storage
from .config import CACHE_DIR, DEFAULT_ARCHIVE
from .extraction import MAX_INLINE_IMAGE_BYTES, extract_pages, failed_page, keep_partial_expectations
from .provider_http import ProviderPayloadError, ProviderResponseError, ProviderRunError, ProviderUnavailableError
from .provider_selection import ExtractionConnection

PAGES_PER_REQUEST=4
MAX_PARALLEL_REQUESTS=2
MAX_CONSECUTIVE_UNAVAILABLE_PAGES=3
SERVICE_COOLDOWN_SECONDS=12
SUPPORTED_IMAGES={'.png','.jpg','.jpeg','.webp','.tif','.tiff','.bmp'}

def count_pages(source: str) -> int:
    path=Path(source)
    if path.is_dir(): return sum(1 for p in path.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_IMAGES)
    if path.suffix.lower()=='.pdf':
        doc=fitz.open(source)
        try: return doc.page_count
        finally: doc.close()
    return 1

def render_pages(source: str, staging: Path, only_pages: set[int] | None = None, *, on_error=None):
    """Yield each image only as the next request batch needs it."""
    path=Path(source)
    if only_pages is not None and not only_pages:
        return
    is_pdf=path.is_file() and path.suffix.lower()=='.pdf'
    with fitz.open(source) if is_pdf else nullcontext() as doc:
        if doc is None:
            files=sorted(p for p in path.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_IMAGES) if path.is_dir() else [path]
        total=len(doc) if doc is not None else len(files)
        for number in range(1,total+1):
            if only_pages is not None and number not in only_pages:
                continue
            out=staging/f'page_{number:04d}.png'
            try:
                if doc is not None:
                    doc[number-1].get_pixmap(matrix=fitz.Matrix(2.5,2.5),alpha=False).save(out)
                else:
                    with Image.open(files[number-1]) as im:
                        im.convert('RGB').save(out,'PNG')
            except (OSError,RuntimeError,ValueError,Image.DecompressionBombError) as exc:
                if on_error is None:
                    raise
                on_error(number, f'تعذّر تجهيز صورة الصفحة {number} من الملف ({type(exc).__name__}).')
                continue
            yield number,str(out)

def _page_chunks(page_iter, group_size=lambda:PAGES_PER_REQUEST):
    batch=[]; size=0
    for item in page_iter:
        page_size=Path(item[1]).stat().st_size
        if batch and size+page_size>MAX_INLINE_IMAGE_BYTES:
            yield batch
            batch=[]; size=0
        batch.append(item); size+=page_size
        if len(batch)>=group_size():
            yield batch
            batch=[]; size=0
    if batch: yield batch

def _page_document(result):
    document=dict(result.get('document') or {})
    rows=result.get('applicants',[])
    if document.get('document_kind')=='attachment_table' and rows:
        entries=sorted(rows,key=lambda r:r.get('name_row',0))
        if [r.get('name_row') for r in entries]==list(range(1,len(entries)+1)) and all(
            r.get('target_type')=='individual' and storage.verified_reading(r) for r in entries
        ):
            for field,value in zip(('attachment_first','attachment_last','attachment_count'),
                                   (entries[0]['name'],entries[-1]['name'],len(entries))):
                if not document.get(field):
                    document[field]=value
    return document

def _printed_key(value):
    text=unicodedata.normalize('NFKC',str(value or ''))
    return ''.join(str(unicodedata.decimal(c)) if c.isdecimal() else c
                   for c in text if not c.isspace() and not unicodedata.combining(c))

def _attachment_strength(cover, table):
    ends=('attachment_first','attachment_last')
    cover_ends=tuple(_printed_key(cover[k]) for k in ends)
    table_ends=tuple(_printed_key(table[k]) for k in ends)
    cover_count=int(cover['attachment_count'] or 0)
    table_count=int(table['attachment_count'] or 0)
    if cover_count and table_count and cover_count!=table_count:
        return 0
    if any(a and b and a!=b for a,b in zip(cover_ends,table_ends)):
        return 0
    if all(cover_ends) and cover_ends==table_ends and cover_count==table_count and cover_count>=3:
        return 2
    cover_ref=tuple(_printed_key(cover[k]) for k in ('document_number','document_date'))
    table_ref=tuple(_printed_key(table[k]) for k in ('document_number','document_date'))
    return int(all(cover_ref) and cover_ref==table_ref)

def link_attachment_covers(batch_id, db_path):
    """Link only a uniquely supported table within this source file."""
    readable,_=storage.processed_pages(batch_id,db_path)
    with storage.connect(db_path) as db:
        documents=db.execute('SELECT * FROM source_pages WHERE batch_id=?',(batch_id,)).fetchall()
        tables=[page for page in documents if page['document_kind']=='attachment_table' and page['page_no'] in readable]
        for cover in documents:
            if cover['document_kind']!='attachment_cover':
                continue
            scores=[(_attachment_strength(cover,table),table['page_no']) for table in tables]
            best=max((score for score,_ in scores),default=0)
            matches=[page for score,page in scores if score==best and score>0]
            linked_page=matches[0] if len(matches)==1 and cover['page_no'] in readable else 0
            db.execute('UPDATE source_pages SET linked_page=? WHERE batch_id=? AND page_no=?',
                       (linked_page,batch_id,cover['page_no']))

@contextmanager
def batch_worker_lock(batch_id, db_path):
    """Serialize workers on this batch; the OS releases the lock if a process exits."""
    identity=os.path.normcase(str(Path(db_path).resolve()))+'|'+batch_id
    key=hashlib.sha256(identity.encode()).hexdigest()
    busy='هذه الدفعة قيد المعالجة في نافذة أخرى. انتظر انتهاء العملية الحالية.'
    if os.name=='nt':
        import ctypes
        from ctypes import wintypes
        api=ctypes.WinDLL('kernel32',use_last_error=True)
        api.CreateMutexW.argtypes=(wintypes.LPVOID,wintypes.BOOL,wintypes.LPCWSTR)
        api.CreateMutexW.restype=wintypes.HANDLE
        api.WaitForSingleObject.argtypes=(wintypes.HANDLE,wintypes.DWORD)
        api.WaitForSingleObject.restype=wintypes.DWORD
        api.CloseHandle.argtypes=(wintypes.HANDLE,)
        api.ReleaseMutex.argtypes=(wintypes.HANDLE,)
        handle=api.CreateMutexW(None,False,'Local\\ArjifAlNahj-'+key)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            status=api.WaitForSingleObject(handle,0)
            if status==258:
                raise RuntimeError(busy)
            if status not in (0,128):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                yield
            finally:
                api.ReleaseMutex(handle)
        finally:
            api.CloseHandle(handle)
    else:
        import fcntl
        from tempfile import gettempdir
        lock_root=Path(gettempdir())/f'arjif-workers-{os.getuid()}'
        lock_root.mkdir(mode=0o700,exist_ok=True)
        with (lock_root/key).open('a+b') as lock_file:
            try:
                fcntl.flock(lock_file,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError(busy) from None
            yield


def _partial_documents(batch_id,db_path):
    with storage.connect(db_path) as db:
        rows=db.execute("""SELECT d.* FROM source_pages d JOIN page_extractions p
            ON d.batch_id=p.batch_id AND d.page_no=p.page_no
            WHERE d.batch_id=? AND p.state='failed' AND p.has_content""",(batch_id,)).fetchall()
    return {row['page_no']:dict(row) for row in rows}


def _run_extraction(fresh, retry_pages, connection, save_group, cancel, db_path, batch_id, on_cooldown=None,
                    expected_documents=None):
    """Keep a bounded queue, reduce request size on overload, then grow on recovery."""
    google=connection.provider=='google'
    max_group=min(2,PAGES_PER_REQUEST) if google else PAGES_PER_REQUEST
    limit=1 if google else max_group
    rejected_groups=0
    chunks=iter(_page_chunks(fresh,lambda:limit))
    old_retries=iter(([page] for page in retry_pages))
    group_retries=deque()
    deferred={}
    retried=set()
    prefer_retry=False
    recoveries=0
    outages=0
    retry_at=0.0
    last_unavailable=None
    halt_error=None
    expectations=dict(expected_documents or {})
    workers=1 if google else MAX_PARALLEL_REQUESTS
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        pending={}
        while True:
            parallelism=1 if limit==1 or outages else workers
            while (len(pending)<parallelism and not cancel() and not halt_error
                   and outages<=MAX_CONSECUTIVE_UNAVAILABLE_PAGES):
                delay=retry_at-time.monotonic()
                if delay>0:
                    if pending:
                        break
                    time.sleep(min(delay,0.25))
                    continue
                try:
                    chunk=None
                    if prefer_retry and outages<MAX_CONSECUTIVE_UNAVAILABLE_PAGES:
                        chunk=group_retries.popleft() if group_retries else next(old_retries,None)
                    if chunk is None:
                        chunk=next(chunks,None)
                        prefer_retry=True
                    else:
                        prefer_retry=False
                    if chunk is None:
                        chunk=group_retries.popleft() if group_retries else next(old_retries,None)
                    if chunk is None and deferred and not pending:
                        page_no=next(iter(deferred))
                        chunk=[deferred.pop(page_no)]
                        retried.add(page_no)
                except (OSError,RuntimeError,ValueError) as exc:
                    # Retain results from requests already running even if the source disappears.
                    halt_error=exc
                    break
                if chunk is None or cancel():
                    break
                previous={n:expectations[n] for n,_ in chunk if n in expectations}
                future=pool.submit(_extract_with_recovery,chunk,connection,cancel,db_path,batch_id,previous)
                pending[future]=(chunk,time.monotonic())
            if not pending:
                break
            finished,_=concurrent.futures.wait(pending,return_when=concurrent.futures.FIRST_COMPLETED)
            for future in sorted(finished,key=lambda item:pending[item][1]):
                chunk,started=pending.pop(future)
                results,error=future.result()
                save_group(chunk,results,time.monotonic()-started)
                for n,result in results.items():
                    if result.get('partial_result'):
                        expectations[n]=result.get('document') or expectations.get(n)
                if isinstance(error,ProviderRunError):
                    halt_error=halt_error or error
                elif isinstance(error,ProviderUnavailableError):
                    last_unavailable=error
                    retry_at=max(retry_at,time.monotonic()+(error.retry_after or 0))
                    limit=1
                    recoveries=0
                    if len(chunk)>1:
                        rejected_groups+=1
                        if google and rejected_groups>=2:
                            max_group=1
                        group_retries.extend([page] for page in chunk if results[page[0]].get('verification_error'))
                        prefer_retry=False
                    else:
                        outages+=1
                        page_no=chunk[0][0]
                        if page_no not in retried:
                            deferred[page_no]=chunk[0]
                        if outages==MAX_CONSECUTIVE_UNAVAILABLE_PAGES:
                            retry_at=max(retry_at,time.monotonic()+SERVICE_COOLDOWN_SECONDS)
                            if on_cooldown and not cancel():
                                on_cooldown()
                elif any(not result.get('verification_error') for result in results.values()):
                    outages=0
                    # Count probes at the current size; a late group or small retry
                    # must not prematurely validate capacity for a larger request.
                    if limit<max_group and len(chunk)==limit:
                        recoveries+=1
                        if recoveries>=2:
                            limit=min(max_group,limit*2)
                            recoveries=0
    if not cancel():
        if halt_error:
            raise halt_error
        if outages>MAX_CONSECUTIVE_UNAVAILABLE_PAGES:
            raise last_unavailable


def process_source(source: str, connection: ExtractionConnection, cache_root: str | Path, db_path,
                   progress, cancel, batch_created=None, resume_batch_id: str | None = None, *, on_cooldown=None):
    source=Path(source)
    total=count_pages(str(source))
    if not total:
        raise RuntimeError('الملف أو المجلد لا يحتوي صفحات قابلة للمعالجة.')
    batch_id=resume_batch_id or storage.create_batch(str(source),db_path=db_path)
    with batch_worker_lock(batch_id,db_path):
        storage.set_batch_total(batch_id,total,db_path)
        if batch_created:
            batch_created(batch_id)
        staging=Path(cache_root)/batch_id
        staging.mkdir(parents=True,exist_ok=True)
        done,failed=storage.processed_pages(batch_id,db_path) if resume_batch_id else (set(),set())
        needed=set(range(1,total+1))-done
        previous_failures=needed&failed
        last_failure=None

        def save_group(chunk,results,elapsed):
            nonlocal last_failure
            count=0
            for page_no,_ in chunk:
                result=results[page_no]
                error=result.get('verification_error','')
                applicants=storage.suggest_name_corrections(result.get('applicants') or [],db_path)
                success=storage.replace_page_requests(batch_id,page_no,applicants,db_path,
                            document=_page_document(result),error=error,elapsed_seconds=elapsed)
                if success:
                    done.add(page_no)
                    failed.discard(page_no)
                    if not error:
                        count+=len(applicants)
                else:
                    failed.add(page_no)
                    last_failure=error
            progress(len(done),total,chunk[0][0],chunk[-1][0],count,elapsed,len(failed))

        def render_failure(number,message):
            save_group([(number,None)],{number:failed_page(message)},0)

        try:
            _run_extraction(render_pages(str(source),staging,needed-previous_failures,on_error=render_failure),
                           render_pages(str(source),staging,previous_failures,on_error=render_failure),
                           connection,save_group,cancel,db_path,batch_id,on_cooldown,
                           _partial_documents(batch_id,db_path) if previous_failures else None)
        finally:
            link_attachment_covers(batch_id,db_path)
        if not cancel() and not done and last_failure:
            raise RuntimeError(last_failure)
    return batch_id,bool(cancel())


def _review_page_images(batch, by_page, archive_dir, temp_dir, documents, on_error):
    missing=set()
    for page_no,page_rows in sorted(by_page.items()):
        source=batch_cache_file(batch['id'],page_no,archive_dir)
        if not source.is_file():
            source=next((Path(r['image_path']) for r in page_rows
                         if r['image_path'] and Path(r['image_path']).is_file()),None)
        if not source and documents.get(page_no) and documents[page_no]['attachment_image']:
            source=Path(documents[page_no]['attachment_image'])
        if source and source.is_file():
            yield page_no,str(source)
        else:
            missing.add(page_no)
    if missing and Path(batch['source_path']).exists():
        yield from render_pages(batch['source_path'],temp_dir,missing,on_error=on_error)
    else:
        for page_no in sorted(missing):
            on_error(page_no,f'تعذرت قراءة صورة الصفحة {page_no} من الأرشيف أو المصدر الأصلي.')

def _assign_checked_rows(existing, fresh):
    """Match page records by identity or explicit printed row, never by array order."""
    if len(existing)==len(fresh)==1:
        if existing[0]['name_row'] and fresh[0].get('name_row') and existing[0]['name_row']!=fresh[0]['name_row']:
            return {}
        return {existing[0]['id']:fresh[0]}
    matches={}; unused=set(range(len(fresh)))
    for old_key,new_key in [('name_row','name_row'),('person_name','name')]:
        old_groups={}; new_groups={}
        for old in existing:
            if old['id'] in matches: continue
            key=old[old_key]
            if old_key=='person_name': key=' '.join((key or old['prior_name'] or '').split())
            if key: old_groups.setdefault(key,[]).append(old)
        for index in unused:
            key=fresh[index].get(new_key)
            if new_key=='name': key=' '.join((key or '').split())
            if key: new_groups.setdefault(key,[]).append(index)
        for key,olds in old_groups.items():
            candidates=new_groups.get(key,[])
            if len(olds)==len(candidates)==1:
                candidate=fresh[candidates[0]]
                if olds[0]['name_row'] and candidate.get('name_row') and olds[0]['name_row']!=candidate['name_row']:
                    continue
                matches[olds[0]['id']]=candidate
                unused.remove(candidates[0])
    return matches

def _update_page_name_checks(db, batch_id, page_no, fresh):
    existing=db.execute('SELECT * FROM requests WHERE batch_id=? AND page_no=? ORDER BY rowid',
                        (batch_id,page_no)).fetchall()
    if all(r['name_status']!='manual' and r['status']!='indexed' and not r['excluded']
                        and not r['image_path'] and not r['details_edited']
                        for r in existing):
        # An unarchived machine reading is a draft. Rebuild it so a full reread can
        # recover people never returned by the older extraction.
        storage.write_page_requests(db,batch_id,page_no,fresh)
        return
    matches=_assign_checked_rows(existing,fresh)
    for old in existing:
        if old['name_status']=='manual' or old['excluded']: continue
        result=matches.get(old['id'],{})
        reading=str(result.get('name') or '').strip()
        previous=str(old['person_name'] or old['prior_name'] or '').strip()
        verified=storage.verified_reading(result)
        changed=bool(previous and ' '.join(previous.split())!=' '.join(reading.split()))
        accepted=verified and not changed
        general=storage.general_reading(result) and not previous
        reason=str(result.get('notes') or '').strip()
        if not result:
            reason='تعذر ربط هذا السجل بطرف واحد في صورة الصفحة. راجع الصورة.'
        elif verified and changed:
            reason='حدّد التحليل طرفاً مختلفاً عن القراءة السابقة. راجع الصورة قبل اعتماده.'
        if len(existing)!=len(fresh):
            reason+=' يختلف عدد السجلات عن عدد الصفوف في القراءة الجديدة. راجع جدول الصفحة.'
        marker='فحص الاسم: '
        notes=(old['notes'] or '').split(marker,1)[0].strip()
        for phrase in ('تطابقت قراءتان','اختلفت القراءة الثانية للاسم','تعذر إكمال القراءة الثانية للاسم'):
            notes=notes.split(phrase,1)[0].rstrip('؛ ')
        notes=old['notes'] if storage.edited_detail(old,'notes') else '\n'.join(filter(None,[notes,marker+reason if reason else '']))
        db.execute("""UPDATE requests SET person_name=?,prior_name=?,name_status=?,confidence=?,
                      notes=?,suggested_name=?,name_evidence=?,role_evidence=?,name_role=?,name_row=?,
                      name_clear=?,status=?,target_type=?,aliases=?,secondary_evidence=?,name_bbox=?,
                      subject=?,ministry=?,sender=?,recipient=?,outcome=?,target_column=?,column_role=?,
                      representatives=?,representative_evidence=? WHERE id=?""",
                   (reading if accepted else '', old['prior_name'] or old['person_name'],
                    'identified' if accepted else 'general' if general else 'review',0,
                    notes,reading if verified and changed else result.get('suggested_name',''),result.get('name_evidence',''),
                    result.get('role_evidence',''),result.get('name_role',''),
                    int(result.get('name_row') or old['name_row'] or 0),int(result.get('name_clear') is True),
                    old['status'] if accepted or general else 'review',result.get('target_type','unknown'),
                    storage.encode_aliases(result.get('aliases') if accepted else None),
                    result.get('secondary_evidence','') if accepted else '',
                    storage.encode_name_bbox(result.get('name_bbox')),
                    old['subject'] if storage.edited_detail(old,'subject') else result.get('subject') or old['subject'],
                    old['ministry'] if storage.edited_detail(old,'ministry') else result.get('ministry') or old['ministry'],
                    result.get('sender') or old['sender'],result.get('recipient') or old['recipient'],
                    result.get('outcome') or old['outcome'],result.get('target_column',''),
                    result.get('column_role',''),storage.encode_aliases(result.get('representatives')),
                    result.get('representative_evidence',''),old['id']))

def _extract_with_recovery(chunk, connection, cancel=lambda:False, db_path=None, batch_id=None, previous=None):
    """Retry missing or unusable page results once and keep all usable results."""
    def read(group):
        with provider_http.trace_requests(db_path,batch_id,[n for n,_ in group]) if db_path is not None else nullcontext():
            results=extract_pages(group,connection)
        for n,_ in group:
            if previous and previous.get(n) and n in results:
                results[n]=keep_partial_expectations(previous[n],results[n])
        return results
    try:
        pages=read(chunk)
    except (ProviderRunError,ProviderUnavailableError) as exc:
        return {n:failed_page(str(exc)) for n,_ in chunk},exc
    except (OSError, RuntimeError) as exc:
        pages={n:failed_page(str(exc)) for n,_ in chunk}
        if not isinstance(exc,ProviderResponseError) or (len(chunk)==1 and isinstance(exc,ProviderPayloadError)):
            return pages,None
    pages={number:pages.get(number) or failed_page('لم تصل نتيجة الصفحة من مزوّد الاستخراج.')
           for number,_ in chunk}
    for page in chunk:
        number=page[0]
        original=pages[number]
        if original.get('applicants') and not original.get('verification_error'):
            continue
        if cancel():
            break
        try:
            new=read([page]).get(number)
            if new and original.get('partial_result'):
                new=keep_partial_expectations(original.get('document'),new)
            if new and (not original.get('partial_result') or not new.get('verification_error')
                        or (new.get('partial_result') and len(new['applicants'])>=len(original['applicants']))):
                pages[number]=new
        except (ProviderRunError,ProviderUnavailableError) as exc:
            if not original.get('partial_result'):
                pages[number]=failed_page(str(exc))
            return pages,exc
        except (OSError, RuntimeError) as exc:
            if not original.get('partial_result'):
                pages[number]=failed_page(str(exc))
    return pages,None

def recheck_batch_names(batch_id: str, connection: ExtractionConnection, db_path,
                        archive_dir: str | None, progress=None, *, only_pages: set[int] | None = None) -> int:
    """Persist each successful reread without invalidating earlier results on a later failure."""
    with batch_worker_lock(batch_id,db_path):
        rows=storage.list_batch(batch_id,db_path)
        batch=storage.get_batch(batch_id,db_path)
        if not batch:
            raise RuntimeError('تعذّر العثور على الدفعة.')
        documents={p['page_no']:p for p in storage.list_source_pages(batch_id,db_path)}
        by_page={}
        for row in rows:
            by_page.setdefault(row['page_no'],[]).append(row)
        source=Path(batch['source_path'])
        if source.exists():
            total=count_pages(str(source))
            storage.set_batch_total(batch_id,total,db_path)
        else:
            total=batch['total_pages'] or max(set(by_page)|set(documents),default=0)
        selected=set(range(1,total+1)) if only_pages is None else set(only_pages)
        excluded={n for n,records in by_page.items() if all(r['excluded'] for r in records)}
        selected-=excluded
        if not selected:
            raise RuntimeError('لا توجد صفحات متاحة للتحليل.')
        saved=set()
        errors={}

        def save_group(chunk,pages,elapsed):
            for page_no,_ in chunk:
                page=pages[page_no]
                message=page.get('verification_error','')
                storage.replace_page_requests(batch_id,page_no,
                    storage.suggest_name_corrections(page.get('applicants') or [],db_path),db_path,
                    document=_page_document(page),error=message,elapsed_seconds=elapsed,
                    update_existing=_update_page_name_checks)
                if message:
                    errors[page_no]=message
                else:
                    errors.pop(page_no,None)
                    saved.add(page_no)
            if progress:
                progress(len(saved),len(selected))

        def render_failure(number,message):
            save_group([(number,None)],{number:failed_page(message)},0)

        last_error=None
        try:
            with TemporaryDirectory(prefix='arjif-check-') as temp_dir:
                images=_review_page_images(batch,{n:by_page.get(n,[]) for n in selected},
                                           archive_dir,Path(temp_dir),documents,render_failure)
                _run_extraction(images,(),connection,save_group,lambda:False,db_path,batch_id,
                                expected_documents=_partial_documents(batch_id,db_path))
        except (OSError,RuntimeError,ValueError) as exc:
            last_error=exc
        finally:
            link_attachment_covers(batch_id,db_path)
        if saved!=selected:
            reason=str(last_error or next(iter(errors.values()),'تعذّرت قراءة بقية الصفحات.'))
            raise RuntimeError(f'حُفظ فحص {len(saved)} من {len(selected)} صفحة. {reason}') from last_error
        return len(saved)

def clean_filename(name: str) -> str:
    name=re.sub(r'[\\/:*?"<>|\x00-\x1f]',' ',name)
    name=' '.join(name.split()).strip(' .')
    name=name[:100].rstrip(' .') or 'اسم غير واضح'
    if re.fullmatch(r'(?i:con|aux|nul|prn|com[1-9¹²³]|lpt[1-9¹²³])',name.split('.')[0]):
        return '_'+name
    return name

def batch_cache_dir(batch_id: str, archive_dir: str | None = None) -> Path:
    roots=[CACHE_DIR]
    for base in (Path(archive_dir) if archive_dir else DEFAULT_ARCHIVE,DEFAULT_ARCHIVE):
        root=base/'.staging'
        if root not in roots: roots.append(root)
    for root in roots:
        candidate=root/batch_id
        if candidate.is_dir(): return candidate
    return roots[0]/batch_id

def batch_cache_file(batch_id: str, page_no: int, archive_dir: str | None = None) -> Path:
    filename=f'page_{page_no:04d}.png'
    for root in _cache_roots(archive_dir):
        candidate=root/batch_id/filename
        if candidate.is_file(): return candidate
    return CACHE_DIR/batch_id/filename

def _cache_roots(archive_dir: str | None = None):
    roots=[CACHE_DIR]
    for base in (Path(archive_dir) if archive_dir else DEFAULT_ARCHIVE,DEFAULT_ARCHIVE):
        root=base/'.staging'
        if root not in roots: roots.append(root)
    return roots

def cleanup_batch_cache(batch_id: str, archive_dir: str | None = None) -> None:
    for root in _cache_roots(archive_dir):
        target=root/batch_id
        try: target.resolve().relative_to(root.resolve())
        except (ValueError,OSError): continue
        if target.is_dir(): shutil.rmtree(target,ignore_errors=True)
        try: root.rmdir()
        except OSError: pass

def cleanup_stale_cache(db_path, archive_dir: str | None = None) -> None:
    """Drop orphaned and already archived page renders; keep pages needed for review/resume."""
    active=set()
    with storage.connect(db_path) as db:
        batches=db.execute('SELECT id,source_path FROM batches').fetchall()
        for batch in batches:
            rows=db.execute('SELECT status FROM requests WHERE batch_id=? AND excluded=0',(batch['id'],)).fetchall()
            has_review=any(r['status']=='review' for r in rows)
            keep_for_restore=not Path(batch['source_path']).exists() and db.execute(
                'SELECT 1 FROM requests WHERE batch_id=? AND excluded=1 LIMIT 1',(batch['id'],)
            ).fetchone() is not None
            try: incomplete=len(storage.processed_pages(batch['id'],db_path)[0])<count_pages(batch['source_path'])
            except Exception: incomplete=False
            if has_review or incomplete or keep_for_restore: active.add(batch['id'])
    for root in _cache_roots(archive_dir):
        if not root.is_dir(): continue
        for child in root.iterdir():
            if child.is_dir() and child.name not in active:
                shutil.rmtree(child,ignore_errors=True)
        try: root.rmdir()
        except OSError: pass

def _write_archive_image(source: Path, target: Path) -> None:
    if source.resolve()==target.resolve():
        return
    fd, filename = mkstemp(prefix='.saving-', suffix='.png', dir=target.parent)
    os.close(fd)
    temp = Path(filename)
    try:
        if source.suffix.lower()=='.png':
            shutil.copy2(source,temp)
        else:
            with Image.open(source) as image:
                image.convert('RGB').save(temp,'PNG')
        os.replace(temp,target)
    finally:
        temp.unlink(missing_ok=True)

def archive_image_directory(archive_dir, package_name):
    package = Path(archive_dir).resolve() / clean_filename(package_name)
    images = package / 'الصور'
    if package.resolve() != package or images.resolve() != images:
        raise ValueError('اختر حزمة يكون مجلد الصور فيها داخل مكان الحفظ المحدد.')
    return images


def _archive_image_key(path):
    return os.path.normcase(str(path.resolve()))


def _image_digest(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def _own_image(db, batch_id, path, source):
    if path.resolve() == source.resolve():
        return
    db.execute("""INSERT OR REPLACE INTO archive_image_fingerprints(batch_id,path,sha256)
                 VALUES (?,?,?)""", (batch_id, _archive_image_key(path), _image_digest(path)))


def _usable_archive_image(db, batch_id, previous):
    if previous is None or previous.is_symlink() or not previous.is_file():
        return None
    recorded = db.execute("SELECT sha256 FROM archive_image_fingerprints WHERE batch_id=? AND path=?",
                          (batch_id, _archive_image_key(previous))).fetchone()
    if recorded is not None and _image_digest(previous) != recorded['sha256']:
        return None
    return previous


def _archive_covers(db, batch, images_dir, archive_dir, temp_dir):
    covers=db.execute("""SELECT p.* FROM source_pages p WHERE p.batch_id=? AND p.document_kind='attachment_cover'
                         AND EXISTS (SELECT 1 FROM requests r WHERE r.batch_id=p.batch_id
                                     AND r.page_no=p.page_no AND r.excluded=0)
                         ORDER BY p.page_no""",(batch['id'],)).fetchall()
    for cover in covers:
        page=cover['page_no']
        path=Path(cover['attachment_image']) if cover['attachment_image'] else None
        previous=_usable_archive_image(db,batch['id'],path)
        source=batch_cache_file(batch['id'],page,archive_dir)
        if not source.is_file():
            source=previous
        if (not source or not source.is_file()) and Path(batch['source_path']).exists():
            images=dict(render_pages(batch['source_path'],temp_dir,{page}))
            source=Path(images[page]) if page in images else None
        if not source or not source.is_file():
            raise RuntimeError(f'تعذر العثور على صورة كتاب الإحالة في الصفحة {page}.')
        if previous and previous.parent.resolve()==images_dir.resolve() and previous.is_file():
            target=previous
        else:
            base=f'كتاب إحالة - صفحة {page}'
            target=images_dir/(base+'.png')
            serial=1
            while target.exists() or target.is_symlink():
                serial+=1
                target=images_dir/(f'{base} ({serial}).png')
        _write_archive_image(source,target)
        _own_image(db,batch['id'],target,source)
        db.execute('UPDATE source_pages SET attachment_image=? WHERE batch_id=? AND page_no=?',
                   (str(target),batch['id'],page))

def save_named_images(batch_id: str, archive_dir: str, db_path, package_name: str):
    rows=storage.list_batch(batch_id,db_path)
    images_dir=archive_image_directory(archive_dir,package_name)
    images_dir.mkdir(parents=True,exist_ok=True)
    reserved={}
    for row in rows:
        if row['image_path']:
            key=_archive_image_key(Path(row['image_path']))
            reserved.setdefault(key,set()).add(row['id'])
    claimed=set()
    batch=storage.get_batch(batch_id,db_path)
    page_sources={}
    with TemporaryDirectory(prefix='arjif-export-') as temp_dir, storage.connect(db_path) as db:
        for row in rows:
            if storage.is_general_request(row):
                db.execute("UPDATE requests SET status='indexed' WHERE id=?",(row['id'],))
                continue
            if not storage.can_export_name(row):
                continue
            name=str(row['person_name']).strip()
            base=clean_filename(name)
            page=int(row['page_no'])
            path=Path(row['image_path']) if row['image_path'] else None
            previous=_usable_archive_image(db,batch_id,path)
            target=images_dir/(base+'.png')
            if (previous and previous.parent.resolve()==images_dir.resolve()
                    and (previous.stem==base or previous.stem.startswith(base+' - '))):
                target=previous
            serial=0
            while True:
                key=_archive_image_key(target)
                owned_previous=previous and previous.resolve()==target.resolve() and reserved.get(key)=={row['id']}
                if not target.is_symlink() and key not in claimed and (not target.exists() or owned_previous):
                    break
                serial+=1
                suffix=f' - صفحة {page}' + (f' ({serial})' if serial>1 else '')
                target=images_dir/(base+suffix+'.png')
            claimed.add(key)
            source=batch_cache_file(batch_id,page,archive_dir)
            if not source.is_file():
                source=previous if previous and previous.is_file() else page_sources.get(page)
            if not source and batch and Path(batch['source_path']).exists():
                rendered=dict(render_pages(batch['source_path'],Path(temp_dir),{page}))
                if page in rendered:
                    source=page_sources[page]=Path(rendered[page])
            if not source or not source.is_file():
                raise RuntimeError(f"تعذر العثور على صورة الصفحة {page} لحفظها باسم {name}.")
            _write_archive_image(source,target)
            _own_image(db,batch_id,target,source)
            reserved[key]={row['id']}
            db.execute("UPDATE requests SET image_path=?,status='indexed' WHERE id=?",(str(target),row['id']))
        if batch:
            _archive_covers(db,batch,images_dir,archive_dir,Path(temp_dir))



def prune_excluded_images(batch_id, archive_dir, db_path, package_name):
    """Remove excluded images from a successfully re-exported package if ownership can be verified."""
    images_dir = archive_image_directory(archive_dir, package_name)
    if not images_dir.is_dir():
        return 0

    retained = 0
    with TemporaryDirectory(prefix='arjif-prune-') as temp_dir, storage.connect(db_path) as db:
        db.execute('BEGIN IMMEDIATE')
        batch = db.execute('SELECT source_path FROM batches WHERE id=?', (batch_id,)).fetchone()
        if batch is None:
            return 0
        source = Path(batch['source_path']) if batch['source_path'] else None
        source_available = source is not None and source.exists()
        fingerprints = dict(db.execute(
            'SELECT path,sha256 FROM archive_image_fingerprints WHERE batch_id=?', (batch_id,)
        ))
        references = {}
        for ref in db.execute("""SELECT batch_id,page_no,id,image_path AS path,excluded
                                 FROM requests WHERE image_path<>''
                                 UNION ALL
                                 SELECT p.batch_id,p.page_no,NULL,p.attachment_image,
                                        NOT EXISTS(SELECT 1 FROM requests r WHERE r.batch_id=p.batch_id
                                                   AND r.page_no=p.page_no AND r.excluded=0)
                                 FROM source_pages p WHERE p.attachment_image<>''"""):
            path = Path(ref['path'])
            if path.suffix.lower() == '.png' and path.parent.resolve() == images_dir:
                references.setdefault(images_dir / path.name, []).append(ref)

        original_digests = {}
        for path, refs in references.items():
            if any(ref['batch_id'] != batch_id or not ref['excluded'] for ref in refs):
                continue
            try:
                before = path.lstat()
            except FileNotFoundError:
                before = None
            except OSError:
                retained += 1
                continue
            if before is not None and not S_ISREG(before.st_mode):
                retained += 1
                continue
            key = _archive_image_key(path)
            if before is not None:
                pages = {ref['page_no'] for ref in refs}
                try:
                    expected = fingerprints.get(key)
                    if expected is None and len(pages) == 1:
                        page = next(iter(pages))
                        if page not in original_digests:
                            original_digests[page] = _legacy_image_digest(
                                batch_id, source, page, archive_dir, Path(temp_dir)
                            )
                        expected = original_digests[page]
                    if expected is None or _image_digest(path) != expected:
                        retained += 1
                        continue
                    if not source_available:
                        for page in pages:
                            cache = batch_cache_file(batch_id, page, archive_dir)
                            if not cache.is_file():
                                cache.parent.mkdir(parents=True, exist_ok=True)
                                _write_archive_image(path, cache)
                    after = path.lstat()
                    if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
                        retained += 1
                        continue
                    path.unlink()
                except (OSError, ValueError, RuntimeError):
                    retained += 1
                    continue
            for ref in refs:
                if ref['id'] is None:
                    db.execute("UPDATE source_pages SET attachment_image='' WHERE batch_id=? AND page_no=?",
                               (batch_id, ref['page_no']))
                else:
                    db.execute("UPDATE requests SET image_path='' WHERE id=?", (ref['id'],))
            db.execute('DELETE FROM archive_image_fingerprints WHERE batch_id=? AND path=?', (batch_id, key))
    return retained


def _legacy_image_digest(batch_id, source, page, archive_dir, temp_dir):
    # Older exports lack a recorded fingerprint. Compare against a fresh render or review cache.
    cache = batch_cache_file(batch_id, page, archive_dir)
    if cache.is_file():
        return _image_digest(cache)
    if source is not None and source.exists():
        rendered = next(render_pages(str(source), temp_dir, {page}), None)
        if rendered:
            return _image_digest(Path(rendered[1]))
    return None
