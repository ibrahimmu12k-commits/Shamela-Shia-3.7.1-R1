# -*- coding: utf-8 -*-
"""Ultra-Fast Persistent Multi-JVM Sharded Downloader & Native Lucene 10.6.1 Indexer (v3.1).

Runs in ext_runtime (Python 3.12 + zstandard + JPype).
Architecture:
  - Spawns N persistent shard worker processes (default min(6, cpu_count//2)), each hosting
    its own warm JVM with Shamela's position-compatible text, morphology and length indexing.
  - Zero GIL contention, zero MemoryStemStore synchronized lock contention across shards.
  - Processes books in continuous rolling waves (default 60 books/wave) without ever restarting JVMs.
  - Inside each shard: concurrent Keep-Alive HTTP/1.1 downloads + in-RAM zstd/SQLite extraction
    overlap 100% with single-threaded lock-free Lucene shard indexing (BEST_SPEED + NoMergePolicy).
  - Emits `wave_ready` JSON events containing finished Lucene shard directories so Shamela merges
    them into database/store/page & title in parallel via native `IndexWriter.addIndexes()`.
  - Supports graceful stop via `--stop-file`: finishes in-flight books cleanly and commits partial wave.
"""
import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
import json
import multiprocessing as mp
import os
from pathlib import Path
import queue
import re
import shutil
import sqlite3
import sys
import threading
import time
import traceback
import uuid

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

import abl_worker  # noqa: E402

_DIGITS_RE = re.compile(r"\d+")

# Exact Shamela v4 analyzer tables (extracted verbatim from engine.pyc / search_variants.pyc)
_BASIC_CHAR_MAP = {
    "ـ": "", "ﷺ": "", "ﷻ": "", "\ufd40": "", "\ufd4f": "", "\ufdff": "",
    "\ufd4a": "", "\ufd44": "", "\ufd43": "", "\ufd45": "", "\ufd42": "",
    "\ufd41": "", "\ufdfe": "", "\ufd4e": "", "\ufd47": "", "\ufd4d": "",
    "\ufd48": "", "\ufd49": "", "\ufd4c": "", "﷽": "", "\ufd4b": "",
    "\ufdcf": "", "\ufd46": "",
    "گ": "ك", "پ": "ب", "چ": "ج",
}
_DIACRITICS_MAP = {c: "" for c in ("َ", "ً", "ُ", "ٌ", "ِ", "ٍ", "ْ", "ّ")}
_HAMZA_MAP = {"أإ": "أئ"}
_NORM_MAP_1 = {"ٱ": "ا", "آ": "ا", "أ": "ا", "إ": "ا", "ى": "ي", "ؤ": "و", "ة": "ه"}
_NORM_MAP_2 = {"ءا": "ء", "يء": "ئ"}
_NORM_MAP_3 = {
    "ئو": "وو", "ءو": "وو", "رحمان": "رحمن", "سماوات": "سموات",
    "مائه": "مئه", "مائت": "مئت", "سماعيل": "سمعيل", "براهام": "براهيم",
    "اسحاق": "اسحق", "هاذا": "هذا", "هاذين": "هذين", "هاؤلاء": "هؤلاء", "اولائك": "اولئك",
}
_NORM_MAP_4 = {"ئ": "ي", "داوود": "داود", "طاووس": "طاوس"}
_NORM_MAP_5 = {"سفراين": "سفرايين"}
_SPELLINGS = (
    ("ياأيها", "يا أيها"), ("ياقوم", "يا قوم"), ("وياقوم", "ويا قوم"), ("ياموسى", "يا موسى"),
    ("يابني", "يا بني"), ("ياأهل", "يا أهل"), ("ياأبت", "يا أبت"), ("ياليتني", "يا ليتني"),
    ("ياأبانا", "يا أبانا"), ("ياويلنا", "يا ويلنا"), ("ياأولي", "يا أولي"), ("يامريم", "يا مريم"),
    ("ياآدم", "يا آدم"), ("وياآدم", "ويا آدم"), ("ياعيسى", "يا عيسى"), ("يانوح", "يا نوح"),
    ("ياإبراهيم", "يا إبراهيم"), ("ياويلتا", "يا ويلتا"), ("يامعشر", "يا معشر"), ("ياشعيب", "يا شعيب"),
    ("ياليت", "يا ليت"), ("ياعباد", "يا عباد"), ("ياليتنا", "يا ليتنا"), ("ياصالح", "يا صالح"),
    ("يافرعون", "يا فرعون"), ("يالوط", "يا لوط"), ("ياصاحبي", "يا صاحبي"), ("ياإبليس", "يا إبليس"),
    ("ياذا", "يا ذا"), ("يارب", "يا رب"), ("ياهامان", "يا هامان"), ("ياعبادي", "يا عبادي"),
    ("يانساء", "يا نساء"), ("ياقومنا", "يا قومنا"), ("ياحسرتنا", "يا حسرتنا"), ("ياأرض", "يا أرض"),
    ("وياسماء", "ويا سماء"), ("ياهود", "يا هود"), ("يابشرى", "يا بشرى"), ("ياأسفا", "يا أسفا"),
    ("ياويلتنا", "يا ويلتنا"), ("يازكريا", "يا زكريا"), ("يايحيى", "يا يحيى"), ("ياأخت", "يا أخت"),
    ("ياهارون", "يا هارون"), ("ياسامري", "يا سامري"), ("يانار", "يا نار"), ("ياجبال", "يا جبال"),
    ("ياحسرة", "يا حسرة"), ("ياداوود", "يا داوود"), ("ياحسرتا", "يا حسرتا"), ("ياأيه", "يا أيه"),
    ("يامالك", "يا مالك"), ("ياليتها", "يا ليتها"), ("ياأيتها", "يا أيتها"), ("هاأنتم", "ها أنتم"),
    ("هأنتم", "ها أنتم"), ("هاأنا", "ها أنا"), ("وهاأنا", "وها أنا"), ("هأنا", "ها أنا"),
    ("وهأنا", "وها أنا"), ("فهأنا", "فها أنا"), ("وهأنت", "وها أنت"), ("هاأنذا", "ها أنذا"),
    ("وهاأنذا", "وها أنذا"), ("فهاأنذا", "فها أنذا"), ("هأنذا", "ها أنذا"), ("وهأنذا", "وها أنذا"),
    ("فهأنذا", "فها أنذا"), ("هاهنا", "ها هنا"), ("وهاهنا", "وها هنا"), ("فهاهنا", "فها هنا"),
    ("ههنا", "ها هنا"), ("وههنا", "وها هنا"), ("فههنا", "فها هنا"), ("هاهو", "ها هو"),
    ("وهاهو", "وها هو"), ("فهاهو", "فها هو"), ("هاهي", "ها هي"), ("وهاهي", "وها هي"),
    ("فهاهي", "فها هي"), ("هاهم", "ها هم"), ("وهاهم", "وها هم"), ("فهاهم", "فها هم"),
    ("يبنؤم", "يا ابن أم"), ("يابنؤم", "يا ابن أم"), ("ويكأن", "وي كأن"),
    ("ويكأنه", "وي كأنه"), ("ويكأنك", "وي كأنك"), ("ااذا", "أئذا"), ("اانا", "أئنا"),
    ("االه", "أئله"), ("اانكم", "أئنكم"), ("اانك", "أئنك"), ("اافكا", "أئفكا"), ("اان", "أئن"),
)


def _jmap(jpype, d):
    hm = jpype.JClass("java.util.HashMap")()
    for k, v in d.items():
        hm.put(k, v)
    return hm


def _jlset(jpype, items):
    ls = jpype.JClass("java.util.LinkedHashSet")()
    for it in items:
        ls.add(it)
    return ls


def _tokenize_str(jpype, text, analyzer):
    CharTermAttribute = jpype.JClass("org.apache.lucene.analysis.tokenattributes.CharTermAttribute")
    ts = analyzer.tokenStream("body", text)
    attr = ts.addAttribute(CharTermAttribute)
    out = []
    try:
        ts.reset()
        while ts.incrementToken():
            out.append(str(attr.toString()))
        ts.end()
    finally:
        ts.close()
    return " ".join(out)


def _build_exact_shamela_wrapper(jpype):
    """Use the 3.0 rules for positions-only indexing; never for highlighting."""
    CustomAnalyzer = jpype.JClass("ws.shamela.CustomAnalyzer")
    MorphologyAnalyzer = jpype.JClass("shamela.download.CachedMorphology")
    MemoryStemStore = jpype.JClass("ws.shamela.MemoryStemStore")
    PerFieldAnalyzerWrapper = jpype.JClass("org.apache.lucene.analysis.miscellaneous.PerFieldAnalyzerWrapper")
    WhitespaceAnalyzer = jpype.JClass("org.apache.lucene.analysis.core.WhitespaceAnalyzer")

    # 1. Exact charFilters(is_diacritics=False, is_hamza=False, is_numbers=True) -> tokenizer='letter'
    char_maps = [
        _jmap(jpype, _BASIC_CHAR_MAP),
        _jmap(jpype, _DIACRITICS_MAP),
        _jmap(jpype, _HAMZA_MAP),
        _jmap(jpype, _NORM_MAP_1),
        _jmap(jpype, _NORM_MAP_2),
        _jmap(jpype, _NORM_MAP_3),
        _jmap(jpype, _NORM_MAP_4),
        _jmap(jpype, _NORM_MAP_5),
    ]
    cf_set = _jlset(jpype, char_maps)

    # 2. Exact _synonyms('letter', char_maps)
    base_an = CustomAnalyzer("letter", cf_set, _jlset(jpype, [_jmap(jpype, {"ابن": "بن"})]))
    syn_dict = {"ابن": "بن"}
    for sp, searched in _SPELLINGS:
        k_toks = _tokenize_str(jpype, sp, base_an).split()
        if len(k_toks) == 1:
            v_toks = _tokenize_str(jpype, searched, base_an).split()
            syn_dict[k_toks[0]] = "\x00".join(v_toks)
    base_an.close()

    shamela_an = jpype.JClass("shamela.download.BulkAnalyzer")("letter", cf_set, _jlset(jpype, [_jmap(jpype, syn_dict)]))
    white_an = WhitespaceAnalyzer()

    # 3. Exact MorphologyAnalyzer(basicMap, MemoryStemStore, remove_tashkeel=True)
    basic_set = _jlset(jpype, [_jmap(jpype, _DIACRITICS_MAP), _jmap(jpype, _BASIC_CHAR_MAP)])
    stem_store = MemoryStemStore(120000)
    morph_an = MorphologyAnalyzer(basic_set, stem_store)

    fmap = jpype.JClass("java.util.HashMap")()
    for f in ("body", "foot", "comment", "hint", "content", "name", "quote", "single", "double", "author"):
        fmap.put(f, shamela_an)
    for f in ("m_body", "m_foot", "m_comment", "m_hint", "m_content", "m_name"):
        fmap.put(f, morph_an)
    for f in ("n_body", "n_foot", "n_comment", "n_hint", "n_content", "n_name", "esnad"):
        fmap.put(f, white_an)

    return PerFieldAnalyzerWrapper(white_an, fmap)


def _start_worker_jvm(home: Path, heap_mb: int = 512):
    import jpype
    jre_root = home / "app" / "win" / "64" / "jre"
    subdirs = sorted([d for d in jre_root.iterdir() if d.is_dir() and d.name.isdigit()], key=lambda p: int(p.name))
    jvm_dll = subdirs[-1] / "bin" / "server" / "jvm.dll"
    luc_root = home / "app" / "lucene"
    l_subdirs = sorted([d for d in luc_root.iterdir() if d.is_dir() and d.name.isdigit()], key=lambda p: int(p.name))
    os.environ["PATH"] = str(jvm_dll.parent.parent) + os.pathsep + os.environ.get("PATH", "")
    jpype.startJVM(
        str(jvm_dll) if os.name == "nt" else jpype.getDefaultJVMPath(),
        "--add-modules=jdk.incubator.vector",
        "-XX:ActiveProcessorCount=2",  # limit competing compiler and GC threads per JVM
        f"-Xmx{heap_mb}m",
        classpath=[str(l_subdirs[-1] / "*"), str(THIS_DIR / "shamela-fast.jar")],
        convertStrings=True,
    )
    return jpype


def _shard_worker_loop(
    shard_idx: int,
    home_str: str,
    abl_src_str: str,
    stop_file_str: str,
    with_pdf: bool,
    cmd_q: mp.Queue,
    resp_q: mp.Queue,
    page_channels: int,
):
    """Persistent worker process: keeps JVM + HTTP pool warm across unlimited rolling waves."""
    home = Path(home_str)
    abl_src = Path(abl_src_str)
    db_root = home / "database"
    cache_dir = db_root / "abl" / "cache"
    staging_dir = db_root / "abl" / "staging"
    stop_file = Path(stop_file_str) if stop_file_str else None

    dl_pool = volume_pool = http_pool = None
    try:
        jpype = _start_worker_jvm(home, heap_mb=512)
        wrapper = _build_exact_shamela_wrapper(jpype)

        FSDir = jpype.JClass("org.apache.lucene.store.FSDirectory")
        IndexWriter = jpype.JClass("org.apache.lucene.index.IndexWriter")
        IndexWriterConfig = jpype.JClass("org.apache.lucene.index.IndexWriterConfig")
        NoMergePolicy = jpype.JClass("org.apache.lucene.index.NoMergePolicy")
        Lucene104Codec = jpype.JClass("org.apache.lucene.codecs.lucene104.Lucene104Codec")
        Mode = jpype.JClass("org.apache.lucene.codecs.lucene104.Lucene104Codec$Mode")
        Paths = jpype.JClass("java.nio.file.Paths")
        SinglePass = jpype.JClass("shamela.download.SinglePass")
        Document = jpype.JClass("org.apache.lucene.document.Document")
        JField = jpype.JClass("org.apache.lucene.document.Field")
        JFieldType = jpype.JClass("org.apache.lucene.document.FieldType")
        IndexOptions = jpype.JClass("org.apache.lucene.index.IndexOptions")
        NumericDocValuesField = jpype.JClass("org.apache.lucene.document.NumericDocValuesField")

        def _make_ft(stored, tokenized, idx_opts):
            ft = JFieldType()
            ft.setStoreTermVectorOffsets(False)
            ft.setStoreTermVectorPayloads(False)
            ft.setStoreTermVectorPositions(False)
            ft.setStoreTermVectors(False)
            ft.setOmitNorms(True)
            ft.setStored(stored)
            ft.setTokenized(tokenized)
            ft.setIndexOptions(idx_opts)
            ft.freeze()
            return ft

        ft_id = _make_ft(True, False, IndexOptions.DOCS)
        ft_key = _make_ft(False, False, IndexOptions.DOCS)
        ft_text = _make_ft(True, True, IndexOptions.DOCS_AND_FREQS_AND_POSITIONS)
        ft_ana = _make_ft(False, True, IndexOptions.DOCS_AND_FREQS_AND_POSITIONS)

        http_pool = abl_worker.KeepAliveHttpsPool(max_idle=16)
        http_pool.page_channels = page_channels
        # Coordinators waiting on volumes must not occupy the network threads.
        dl_pool = ThreadPoolExecutor(max_workers=6)
        volume_pool = ThreadPoolExecutor(max_workers=8)
        _findall_digits = _DIGITS_RE.findall

        resp_q.put({"type": "worker_ready", "shard": shard_idx})

        def _is_stopped():
            return stop_file is not None and stop_file.exists()

        def _download_one_work(task_item, stop_ev):
            bid = task_item["bid"]
            title = task_item["title"]
            vols = task_item["vols"]
            need_text = not bool(task_item["installed"])
            pdf_vols = [(int(vi), int(sid), str(pl), int(psz)) for vi, sid, pl, psz in vols if int(psz or 0) > 0]
            need_pdf = bool(with_pdf and pdf_vols and not task_item["pdf_installed"])
            if not need_text and not need_pdf:
                return None

            extracted_by_idx = {}
            pdf_results = []
            staging_pdf_dir = staging_dir / "pdf" / str(bid)

            if need_text and not need_pdf and len(vols) == 1:
                vi, sid, plbl, _ = vols[0]
                extracted_by_idx[int(vi)] = abl_worker.fetch_and_extract_single_volume(
                    int(sid), str(plbl), cache_dir, abl_src, stop_ev, http_pool
                )
            else:
                sub_text = {}
                sub_pdf = {}
                if need_text:
                    for vi, sid, plbl, _ in vols:
                        sub_text[volume_pool.submit(
                            abl_worker.fetch_and_extract_single_volume,
                            int(sid), str(plbl), cache_dir, abl_src, stop_ev, http_pool
                        )] = int(vi)
                if need_pdf:
                    for vi, sid, plbl, psz in pdf_vols:
                        sub_pdf[volume_pool.submit(
                            abl_worker.fetch_single_volume_pdf,
                            int(sid), int(vi), str(plbl), int(psz), staging_pdf_dir, abl_src, stop_ev, http_pool
                        )] = int(vi)
                all_sub = list(sub_text.keys()) + list(sub_pdf.keys())
                for sf in as_completed(all_sub):
                    if stop_ev.is_set() or _is_stopped():
                        stop_ev.set()
                        raise InterruptedError("تم إيقاف التنزيل")
                    if sf in sub_text:
                        extracted_by_idx[sub_text[sf]] = sf.result()
                    else:
                        pdf_results.append(sf.result())

            pdf_results.sort(key=lambda x: x["vol_index"])

            if not need_text:
                return {
                    "kind": "pdf_only",
                    "bid": bid,
                    "title": title,
                    "volumes_count": len(vols),
                    "pdfs": pdf_results,
                }

            ordered = [extracted_by_idx[int(vi)] for vi, _, _, _ in vols]
            # Merge volumes & write native Shamela database/book/<xxx>/<bid>.db directly!
            multi = len(ordered) > 1
            merged_pages = []
            merged_toc = []
            next_pno = 1
            next_tid = 1
            for idx_v, (part_lbl, pages, toc) in enumerate(ordered, 1):
                part_str = str(part_lbl or idx_v).strip() or str(idx_v)
                vol_first_pno = next_pno
                local_to_global = {}
                for row in pages:
                    if len(row) == 5:
                        local_seq, pdf_pno, lbl_str, body, foot = row
                    else:
                        local_seq, lbl_str, body, foot = row
                        pdf_pno = local_seq
                    norm_lbl = str(lbl_str).translate(abl_worker._ARABIC_DIGITS_TRANS).strip()
                    pr_int = int(norm_lbl) if norm_lbl.isdigit() else int(local_seq)
                    pdf_p = int(pdf_pno) if (pdf_pno and int(pdf_pno) > 0) else int(local_seq)
                    local_to_global[local_seq] = next_pno
                    merged_pages.append((next_pno, part_str, pr_int, pdf_p, body, foot))
                    next_pno += 1
                vol_root_tid = 0
                if multi:
                    vol_root_tid = next_tid
                    next_tid += 1
                    vol_title = f"الجزء {part_str}" if not part_str.startswith(("الجزء", "المجلد", "ج")) else part_str
                    merged_toc.append((vol_root_tid, vol_first_pno, 0, vol_title))
                raw_to_gtid = {}
                for raw_tid, _lp, _rp, _tt in toc:
                    raw_to_gtid[raw_tid] = next_tid
                    next_tid += 1
                for raw_tid, lp, rp, tt in toc:
                    gtid = raw_to_gtid[raw_tid]
                    gpno = local_to_global.get(lp, vol_first_pno)
                    gpar = raw_to_gtid[rp] if (rp and rp in raw_to_gtid and raw_to_gtid[rp] != gtid) else vol_root_tid
                    merged_toc.append((gtid, gpno, gpar, tt))
            if not merged_toc and merged_pages:
                merged_toc.append((1, 1, 0, "بداية الكتاب"))

            # Write native book SQLite DB atomically
            target_book_db = abl_worker.book_db_path(db_root, bid)
            target_book_db.parent.mkdir(parents=True, exist_ok=True)
            tmp_bdb = target_book_db.with_name(f".{bid}.db.tmp-{uuid.uuid4().hex}")
            con = sqlite3.connect(str(tmp_bdb))
            try:
                con.execute("PRAGMA journal_mode = OFF")
                con.execute("PRAGMA synchronous = OFF")
                con.execute("PRAGMA locking_mode = EXCLUSIVE")
                con.execute("PRAGMA temp_store = MEMORY")
                con.execute("PRAGMA cache_size = -16000")
                con.execute("BEGIN")
                con.execute(
                    "CREATE TABLE page (id INTEGER PRIMARY KEY, part TEXT, page INTEGER, number INTEGER, services TEXT, pdf_page INTEGER)"
                )
                con.execute("CREATE TABLE title (id INTEGER PRIMARY KEY, page INTEGER, parent INTEGER)")
                con.executemany(
                    "INSERT INTO page (id, part, page, number, services, pdf_page) VALUES (?, ?, ?, ?, NULL, ?)",
                    [(pno, ps, pr, pno, pdf_p) for pno, ps, pr, pdf_p, _, _ in merged_pages],
                )
                con.executemany(
                    "INSERT INTO title (id, page, parent) VALUES (?, ?, ?)",
                    [(tid, pno, par) for tid, pno, par, _ in merged_toc],
                )
                con.execute("CREATE INDEX part on page (part)")
                con.execute("CREATE INDEX page_id on page (page)")
                con.execute("CREATE INDEX number on page (number)")
                con.execute("CREATE INDEX parent on title (parent)")
                con.execute("CREATE INDEX correspond on title (page)")
                con.commit()
            finally:
                con.close()

            for attempt in range(5):
                try:
                    os.replace(str(tmp_bdb), str(target_book_db))
                    break
                except OSError:
                    if attempt == 4:
                        tmp_bdb.unlink(missing_ok=True)
                        raise
                    time.sleep(0.1)

            return {
                "kind": "full",
                "bid": bid,
                "title": title,
                "sorter": task_item["sorter"],
                "was_installed": bool(task_item["installed"]),
                "pages": merged_pages,
                "toc": merged_toc,
                "pages_count": len(merged_pages),
                "volumes_count": len(vols),
                "sids": [int(sid) for _, sid, _, _ in vols],
                "pdfs": pdf_results,
            }

        while True:
            msg = cmd_q.get()
            if msg is None or msg.get("cmd") == "shutdown":
                break
            if msg.get("cmd") != "run_wave":
                continue

            wave_id = msg["wave_id"]
            tasks = msg["tasks"]
            wave_dir = Path(msg["wave_dir"])
            p_dir_path = wave_dir / f"p_{shard_idx}"
            t_dir_path = wave_dir / f"t_{shard_idx}"
            p_dir_path.mkdir(parents=True, exist_ok=True)
            t_dir_path.mkdir(parents=True, exist_ok=True)

            stop_ev = threading.Event()
            pd = FSDir.open(Paths.get(str(p_dir_path)))
            td = FSDir.open(Paths.get(str(t_dir_path)))
            pcfg = IndexWriterConfig(wrapper)
            pcfg.setCodec(Lucene104Codec(Mode.BEST_SPEED))
            pcfg.setRAMBufferSizeMB(128.0)
            pcfg.setMergePolicy(NoMergePolicy.INSTANCE)
            pcfg.setUseCompoundFile(False)

            tcfg = IndexWriterConfig(wrapper)
            tcfg.setCodec(Lucene104Codec(Mode.BEST_SPEED))
            tcfg.setRAMBufferSizeMB(128.0)
            tcfg.setMergePolicy(NoMergePolicy.INSTANCE)
            tcfg.setUseCompoundFile(False)

            pw = IndexWriter(pd, pcfg)
            tw = IndexWriter(td, tcfg)

            completed_items = []
            failed_items = []
            has_page_docs = False
            has_title_docs = False

            try:
                # Submit downloads concurrently; index each book the millisecond its download completes!
                in_flight = {}
                t_idx_next = 0
                def fill_queue():
                    nonlocal t_idx_next
                    # Avoid buffering several encyclopedias in one JVM's Python process.
                    pages = sum(t["estimated_pages"] for t in in_flight.values())
                    while t_idx_next < len(tasks) and len(in_flight) < 6 and not _is_stopped():
                        task = tasks[t_idx_next]
                        if in_flight and pages + task["estimated_pages"] > 5000:
                            break
                        t_idx_next += 1
                        pages += task["estimated_pages"]
                        in_flight[dl_pool.submit(_download_one_work, task, stop_ev)] = task

                fill_queue()
                while in_flight:
                    if _is_stopped():
                        stop_ev.set()
                    done_set, _ = wait(in_flight.keys(), timeout=0.5, return_when=FIRST_COMPLETED)
                    for fut in done_set:
                        ti = in_flight.pop(fut)
                        if not stop_ev.is_set():
                            fill_queue()
                        try:
                            res = fut.result()
                        except InterruptedError:
                            continue
                        except Exception as e:
                            failed_items.append([ti["bid"], ti["title"], str(e)])
                            resp_q.put({
                                "type": "book_error",
                                "bid": ti["bid"],
                                "title": ti["title"],
                                "error": str(e),
                            })
                            continue

                        if res is None:
                            continue

                        if res["kind"] == "full":
                            bid = int(res["bid"])
                            bstr = str(bid)
                            pref = bstr + "-"
                            srt = res["sorter"]
                            s_date = int(srt["date"])
                            s_auth = int(srt["author"])
                            s_up = int(srt.get("book_up") or 0)
                            s_grp = int(srt.get("group") or 0)
                            s_gord = int(srt.get("group_order") or 0)

                            # Reuse one Document + fixed per-book metadata fields (cuts JNI calls in half!)
                            p_doc = Document()
                            p_id_f = JField("id", "", ft_id)
                            p_page_f = NumericDocValuesField("page", 0)
                            p_doc.add(p_id_f)
                            p_doc.add(JField("book_key", bstr, ft_key))
                            p_doc.add(NumericDocValuesField("date", s_date))
                            p_doc.add(NumericDocValuesField("author", s_auth))
                            if s_up:
                                p_doc.add(NumericDocValuesField("book_up", s_up))
                            if s_grp:
                                p_doc.add(NumericDocValuesField("group", s_grp))
                            if s_gord:
                                p_doc.add(NumericDocValuesField("group_order", s_gord))
                            p_doc.add(NumericDocValuesField("book", bid))
                            p_doc.add(p_page_f)

                            _clear_page_fields = ("body", "foot", "m_body", "m_foot", "n_body", "n_foot", "len_body", "len_foot")
                            first_p = True
                            for pno, _ps, _pr, _pdfp, body, foot in res["pages"]:
                                if not first_p:
                                    for fn in _clear_page_fields:
                                        p_doc.removeField(fn)
                                else:
                                    first_p = False
                                pno_int = int(pno)
                                b_txt = body if body else ("" if foot else " ")
                                f_txt = foot if foot else ""
                                p_id_f.setStringValue(pref + str(pno_int))
                                p_page_f.setLongValue(pno_int)

                                if b_txt:
                                    p_doc.add(JField("body", b_txt, ft_text))
                                    p_doc.add(JField("m_body", b_txt, ft_ana))
                                    nums = _findall_digits(b_txt)
                                    if nums:
                                        p_doc.add(JField("n_body", " ".join(nums), ft_ana))
                                if f_txt:
                                    p_doc.add(JField("foot", f_txt, ft_text))
                                    p_doc.add(JField("m_foot", f_txt, ft_ana))
                                    fnums = _findall_digits(f_txt)
                                    if fnums:
                                        p_doc.add(JField("n_foot", " ".join(fnums), ft_ana))

                                SinglePass.write(pw, p_doc, True)
                                has_page_docs = True

                            t_doc = Document()
                            t_id_f = JField("id", "", ft_id)
                            t_page_f = NumericDocValuesField("page", 0)
                            t_par_f = JField("parent", "0", ft_key)
                            t_doc.add(t_id_f)
                            t_doc.add(JField("book_key", bstr, ft_key))
                            t_doc.add(NumericDocValuesField("date", s_date))
                            t_doc.add(NumericDocValuesField("author", s_auth))
                            if s_up:
                                t_doc.add(NumericDocValuesField("book_up", s_up))
                            if s_grp:
                                t_doc.add(NumericDocValuesField("group", s_grp))
                            if s_gord:
                                t_doc.add(NumericDocValuesField("group_order", s_gord))
                            t_doc.add(NumericDocValuesField("book", bid))
                            t_doc.add(t_page_f)
                            t_doc.add(t_par_f)

                            _clear_title_fields = ("body", "m_body", "n_body", "len_body")
                            first_t = True
                            for tid, _gpno, gpar, t_txt in res["toc"]:
                                if not t_txt:
                                    continue
                                if not first_t:
                                    for fn in _clear_title_fields:
                                        t_doc.removeField(fn)
                                else:
                                    first_t = False
                                tid_int = int(tid)
                                t_str = str(t_txt)
                                t_id_f.setStringValue(pref + str(tid_int))
                                t_page_f.setLongValue(tid_int)
                                t_par_f.setStringValue(str(int(gpar or 0)))
                                t_doc.add(JField("body", t_str, ft_text))
                                t_doc.add(JField("m_body", t_str, ft_ana))
                                tnums = _findall_digits(t_str)
                                if tnums:
                                    t_doc.add(JField("n_body", " ".join(tnums), ft_ana))
                                SinglePass.write(tw, t_doc, False)
                                has_title_docs = True

                            completed_items.append({
                                "kind": "full",
                                "bid": bid,
                                "title": res["title"],
                                "total_pages": int(res["pages_count"]),
                                "was_installed": bool(res["was_installed"]),
                                "volumes_count": int(res["volumes_count"]),
                                "sids": res["sids"],
                                "pdfs": res["pdfs"],
                            })
                            resp_q.put({
                                "type": "book_indexed",
                                "bid": bid,
                                "title": res["title"],
                                "pages_count": int(res["pages_count"]),
                            })
                        else:
                            completed_items.append(res)
                            resp_q.put({
                                "type": "book_indexed",
                                "bid": int(res["bid"]),
                                "title": res["title"],
                                "pages_count": 0,
                            })

                # Commit both temp shards cleanly (0.15-0.25s with NoMergePolicy + BEST_SPEED)
                if has_page_docs:
                    pw.commit()
                if has_title_docs:
                    tw.commit()
            finally:
                pw.close(); pd.close()
                tw.close(); td.close()

            resp_q.put({
                "type": "shard_wave_done",
                "wave_id": wave_id,
                "shard": shard_idx,
                "page_dir": str(p_dir_path) if has_page_docs else "",
                "title_dir": str(t_dir_path) if has_title_docs else "",
                "items": completed_items,
                "failed": failed_items,
            })

    except Exception:
        resp_q.put({"type": "worker_fatal", "shard": shard_idx, "error": traceback.format_exc()})
    finally:
        for pool in (dl_pool, volume_pool):
            if pool is not None:
                pool.shutdown(wait=True, cancel_futures=True)
        if http_pool is not None:
            http_pool.close_all()


def _balance_wave(tasks, n_shards):
    """Longest estimated work first, without moving books across commit boundaries."""
    buckets = [[] for _ in range(n_shards)]
    loads = [0] * n_shards
    for task in sorted(tasks, key=lambda t: t["weight"], reverse=True):
        idx = min(range(n_shards), key=loads.__getitem__)
        buckets[idx].append(task)
        loads[idx] += task["weight"]
    return buckets


def run_sharded_download(
    home: Path,
    abl_src: Path,
    bids: list,
    all_pending: bool,
    with_pdf: bool,
    num_shards: int,
    wave_size: int,
    stop_file: str,
):
    db_root = home / "database"
    bridge_db = db_root / "abl" / "bridge.db"
    master_db = db_root / "master.db"
    shards_root = db_root / "abl" / "staging" / "shards"
    shards_root.mkdir(parents=True, exist_ok=True)

    # Load targets + volumes + master sorters cleanly
    bcon = sqlite3.connect(bridge_db.resolve().as_uri() + "?mode=ro", uri=True)
    mcon = sqlite3.connect(master_db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        cols = {r[1] for r in bcon.execute("PRAGMA table_info(works)")}
        has_pdf_cols = "pdf_installed" in cols and "pdf_volumes_count" in cols
        if all_pending:
            if with_pdf and has_pdf_cols:
                target_rows = bcon.execute(
                    "SELECT bid, title, volumes_count, installed, pdf_installed "
                    "FROM works WHERE installed = 0 OR (pdf_volumes_count > 0 AND pdf_installed = 0) "
                    "ORDER BY source_order, bid"
                ).fetchall()
            else:
                target_rows = [
                    (r[0], r[1], r[2], r[3], 0)
                    for r in bcon.execute(
                        "SELECT bid, title, volumes_count, installed FROM works WHERE installed = 0 ORDER BY source_order, bid"
                    ).fetchall()
                ]
        else:
            if not bids:
                abl_worker.emit({"event": "done", "installed": 0, "total_works": 0, "failed": []})
                return
            ph = ",".join("?" for _ in bids)
            if has_pdf_cols:
                target_rows = bcon.execute(
                    f"SELECT bid, title, volumes_count, installed, pdf_installed "
                    f"FROM works WHERE bid IN ({ph}) ORDER BY source_order, bid",
                    tuple(bids),
                ).fetchall()
            else:
                target_rows = [
                    (r[0], r[1], r[2], r[3], 0)
                    for r in bcon.execute(
                        f"SELECT bid, title, volumes_count, installed FROM works WHERE bid IN ({ph}) ORDER BY source_order, bid",
                        tuple(bids),
                    ).fetchall()
                ]

        sorter_map = {}
        for r in mcon.execute("SELECT book_id, book_date, main_author, book_up, group_id, group_order FROM book"):
            sorter_map[int(r[0])] = {
                "date": int(r[1] if r[1] is not None else 99999),
                "author": int(r[2] if r[2] is not None else 0),
                "book_up": int(r[3] or 0),
                "group": int(r[4] or 0),
                "group_order": int(r[5] or 0),
            }

        all_tasks = []
        for r in target_rows:
            bid = int(r[0])
            vols = bcon.execute(
                "SELECT vol_index, sid, part_label, pdf_size, page_count, zstd_size FROM work_volumes WHERE bid = ? ORDER BY vol_index",
                (bid,),
            ).fetchall()
            if not vols:
                continue
            # Compressed bytes proxy text density. Pages include per-document costs.
            pages = sum(max(0, int(v[4] or 0)) for v in vols) if not r[3] else 0
            size = sum(max(0, int(v[5] or 0)) for v in vols) if not r[3] else 0
            pdf_size = sum(int(v[3] or 0) for v in vols) if with_pdf and not r[4] else 0
            all_tasks.append({
                "estimated_pages": pages,
                "weight": 1 + pages + size // 768 + pdf_size // 16384,
                "bid": bid,
                "title": r[1] or "",
                "volumes_count": int(r[2] or 1),
                "installed": int(r[3] or 0),
                "pdf_installed": int(r[4] or 0),
                "vols": [(int(v[0]), int(v[1]), str(v[2]), int(v[3] or 0)) for v in vols],
                "sorter": sorter_map.get(bid, {"date": 99999, "author": 0, "book_up": 0, "group": bid, "group_order": 1}),
            })
    finally:
        bcon.close()
        mcon.close()

    total_works = len(all_tasks)
    abl_worker.emit({"event": "start", "total_works": total_works, "with_pdf": bool(with_pdf), "sharded": True})
    if total_works == 0:
        abl_worker.emit({"event": "done", "installed": 0, "total_works": 0, "failed": []})
        return

    cpu_cnt = os.cpu_count() or 4
    # Keep 1.5 GiB free for the GUI, parent and OS. Budget heap plus native threads.
    try:
        import psutil
        ram_budget = max(1, (psutil.virtual_memory().available // (1024**2) - 1536) // 768)
    except (ImportError, OSError):
        ram_budget = 2
    n_shards = max(1, min(num_shards or min(8, max(6, cpu_cnt // 2)), 8, total_works, ram_budget))
    ctx = mp.get_context("spawn")
    cmd_qs = [ctx.Queue() for _ in range(n_shards)]
    resp_q = ctx.Queue()
    procs = []
    for s_idx in range(n_shards):
        p = ctx.Process(
            target=_shard_worker_loop,
            args=(s_idx, str(home), str(abl_src), stop_file or "", bool(with_pdf), cmd_qs[s_idx], resp_q, 28 // n_shards + int(s_idx < 28 % n_shards)),
            daemon=True,
        )
        p.start()
        procs.append(p)

    stop_p = Path(stop_file) if stop_file else None
    def next_response():
        while True:
            try:
                return resp_q.get(timeout=1)
            except queue.Empty:
                for proc in procs:
                    if proc.exitcode is not None:
                        raise RuntimeError(f"توقف عامل الفهرسة قبل إنهاء الدفعة ({proc.exitcode})")

    installed_total = 0
    failed_all = []

    try:
        # Wait for all persistent shard JVMs to initialize (~0.5s parallel)
        ready_cnt = 0
        while ready_cnt < n_shards:
            ev = next_response()
            if ev["type"] == "worker_ready":
                ready_cnt += 1
            elif ev["type"] == "worker_fatal":
                raise RuntimeError(f"فشل تشغيل عامل الفهرسة {ev['shard']}: {ev['error']}")

        # Wave events can exceed the OS pipe buffer. A dedicated emitter lets
        # workers start the next wave while the host drains/merges this one.
        # Process all_tasks in rolling waves (keeping all N JVMs permanently warm!)
        w_sz = max(n_shards * 2, int(wave_size))
        wave_num = 0
        for start_i in range(0, total_works, w_sz):
            if stop_p is not None and stop_p.exists():
                break
            wave_num += 1
            wave_tasks = all_tasks[start_i : start_i + w_sz]
            wave_id = f"w{wave_num}_{uuid.uuid4().hex[:8]}"
            wave_dir = shards_root / wave_id
            wave_dir.mkdir(parents=True, exist_ok=True)

            active_shards = 0
            buckets = _balance_wave(wave_tasks, n_shards)

            for s_idx in range(n_shards):
                if buckets[s_idx]:
                    cmd_qs[s_idx].put({
                        "cmd": "run_wave",
                        "wave_id": wave_id,
                        "wave_dir": str(wave_dir),
                        "tasks": buckets[s_idx],
                    })
                    active_shards += 1

            done_shards = 0
            wave_page_dirs = []
            wave_title_dirs = []
            wave_items = []

            while done_shards < active_shards:
                ev = next_response()
                etype = ev.get("type")
                if etype == "book_indexed":
                    abl_worker.emit({
                        "event": "book_indexed",
                        "bid": ev["bid"],
                        "title": ev["title"],
                        "pages_count": ev["pages_count"],
                    })
                elif etype == "book_error":
                    abl_worker.emit({
                        "event": "book_error",
                        "bid": ev["bid"],
                        "title": ev["title"],
                        "error": ev["error"],
                    })
                elif etype == "shard_wave_done":
                    done_shards += 1
                    if ev.get("page_dir"):
                        wave_page_dirs.append(ev["page_dir"])
                    if ev.get("title_dir"):
                        wave_title_dirs.append(ev["title_dir"])
                    wave_items.extend(ev.get("items") or [])
                    failed_all.extend(ev.get("failed") or [])
                elif etype == "worker_fatal":
                    raise RuntimeError(f"توقف عامل الفهرسة {ev['shard']}: {ev['error']}")

            if wave_items:
                installed_total += len(wave_items)
                abl_worker.emit({
                    "event": "wave_ready",
                    "wave_id": wave_id,
                    "wave_dir": str(wave_dir),
                    "page_dirs": wave_page_dirs,
                    "title_dirs": wave_title_dirs,
                    "items": wave_items,
                })
            else:
                shutil.rmtree(str(wave_dir), ignore_errors=True)
    finally:
        for q in cmd_qs:
            try:
                q.put({"cmd": "shutdown"})
            except Exception:
                pass
        for p in procs:
            p.join(timeout=5)
            if p.is_alive():
                p.terminate()

    abl_worker.emit({
        "event": "done",
        "installed": installed_total,
        "total_works": total_works,
        "failed": failed_all,
    })


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default=str(abl_worker.HOME_DEFAULT))
    ap.add_argument("--abl-source", default=str(abl_worker.ABL_SOURCE_DEFAULT))
    ap.add_argument("--bids", default="")
    ap.add_argument("--bids-stdin", action="store_true")
    ap.add_argument("--all-pending", action="store_true")
    ap.add_argument("--with-pdf", action="store_true")
    ap.add_argument("--shards", type=int, default=0)
    ap.add_argument("--wave-size", type=int, default=60)
    ap.add_argument("--stop-file", default="")
    args = ap.parse_args()

    if args.bids_stdin:
        if args.all_pending or args.bids:
            ap.error("conflicting selection")
        args.bids = sys.stdin.buffer.read(1048577).decode("ascii")
        if len(args.bids) > 1048576 or not all(x.isdigit() for x in args.bids.split(",")):
            ap.error("invalid selection")
    bids = [int(x) for x in args.bids.split(",") if x.strip().isdigit()]
    run_sharded_download(
        Path(args.home),
        Path(args.abl_source),
        bids,
        args.all_pending,
        args.with_pdf,
        args.shards,
        args.wave_size,
        args.stop_file,
    )


if __name__ == "__main__":
    mp.freeze_support()
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception:
        traceback.print_exc()
        sys.exit(1)
