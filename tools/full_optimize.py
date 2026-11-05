# -*- coding: utf-8 -*-
"""
全库一次性优化工具：scan / fix / verify。

设计原则（针对上一轮诊断暴露的问题）：
1. 只做确定性改写，不碰剧情、设定、人名、碎片编号。
2. 改写锚点来自项目权威检测器 check-ai-patterns.js 报出的 excerpt，逐行精确替换。
3. 删「不是A，是B」的否定铺垫时，保留肯定项全部信息，并给无主语句补主语，
   避免上一版机械替换留下的「是X。」式语法断裂。
4. 每轮改写后自动复跑检测器复验；未清零的条目写入待人工清单，不硬改。
5. 全程保持 UTF-8 无 BOM、原有行尾与章节标记。

用法：
    python3 tools/full_optimize.py scan
    python3 tools/full_optimize.py fix [--dry-run] [--rounds 3]
    python3 tools/full_optimize.py verify
"""
from __future__ import annotations

import argparse
import collections
import glob
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHAPTER_GLOB = os.path.join(ROOT, 'chapters', 'volume-*', 'chapter-*-polished.md')
CHECKER = os.path.join(ROOT, '.claude', 'skills', 'story-deslop', 'scripts', 'check-ai-patterns.js')
STATE_DIR = os.path.join(ROOT, '.workbuddy', 'optimization')
AUDIT_PATH = os.path.join(STATE_DIR, 'audit.json')
UNFIXED_PATH = os.path.join(STATE_DIR, 'unfixed.json')
BATCH_SIZE = 25

CJK_RE = re.compile(r'[\u4e00-\u9fff]')
# 卷末标记是 CLAUDE.md 规定的合法结构行，检测器已自行豁免，此处仅供统计兜底
VOLUME_END_RE = re.compile(r'^——第.+卷·.+完——$')


def cjk_count(text: str) -> int:
    """统计中文字符数（项目字数口径）。"""
    return len(CJK_RE.findall(text))


def chapter_files() -> list[str]:
    """按卷、按章号升序列出全部正文文件。"""
    def sort_key(path: str):
        m = re.search(r'chapter-(\d+)-', os.path.basename(path))
        return (int(m.group(1)) if m else 99999, path)
    return sorted(glob.glob(CHAPTER_GLOB), key=sort_key)


def run_checker(files: list[str]) -> list[dict]:
    """分批调用权威检测器，返回全部 findings。

    分批 + 二进制重定向是为了绕开大 stdout 在多字节字符处被截断的问题。
    """
    findings: list[dict] = []
    tmp = os.path.join(STATE_DIR, '_batch.json')
    base = ['node', CHECKER, '--json', '--fail-on=blocking']
    for i in range(0, len(files), BATCH_SIZE):
        with open(tmp, 'wb') as out:
            subprocess.run(base + files[i:i + BATCH_SIZE], stdout=out,
                           stderr=subprocess.DEVNULL, check=False)
        try:
            with open(tmp, encoding='utf-8') as fh:
                findings.extend(json.load(fh)['findings'])
        except (json.JSONDecodeError, KeyError, UnicodeDecodeError) as exc:
            print(f'  [警告] 第 {i // BATCH_SIZE + 1} 批解析失败：{exc}', file=sys.stderr)
    return findings


def summarize(findings: list[dict]) -> dict:
    """按严重级别、类型、卷汇总，供前后对比。"""
    blocking = [f for f in findings if f['severity'] == 'blocking']
    advisory = [f for f in findings if f['severity'] == 'advisory']
    return {
        'total': len(findings),
        'blocking': len(blocking),
        'advisory': len(advisory),
        'blocking_files': len({f['file'] for f in blocking}),
        'by_type': dict(collections.Counter(f['type'] for f in blocking)),
        'by_volume': dict(collections.Counter(f['file'].split(os.sep)[-2] for f in blocking)),
        'advisory_by_type': dict(collections.Counter(f['type'] for f in advisory).most_common()),
    }


def cmd_scan(_args) -> None:
    """全库扫描，写入 audit.json 并打印摘要。"""
    files = chapter_files()
    findings = run_checker(files)
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(AUDIT_PATH, 'w', encoding='utf-8') as fh:
        json.dump(findings, fh, ensure_ascii=False, indent=1)
    print(json.dumps(summarize(findings), ensure_ascii=False, indent=2))


# ---------------------------------------------------------------------------
# 改写逻辑
# ---------------------------------------------------------------------------

def positive_flip_index(excerpt: str) -> int:
    """定位肯定项「是」的下标。

    「不是」里的「是」前面必定是「不」，用否定回顾排除；
    取第一个合法位置，避免把肯定项内部的「是一团金光」误当成翻转点。
    """
    hits = [m.start() for m in re.finditer(r'(?<!不)是', excerpt)]
    return hits[0] if hits else -1


def rewrite_not_is(prefix: str, excerpt: str) -> tuple[str, str] | None:
    """把叙述层「不是A…是B」改写成直接陈述，保留 B 的全部信息。

    返回 (新的前缀, 替换 excerpt 的片段)；无法安全处理时返回 None。
    片段里不再重复「是」，也不会把前缀再拼一次，避免「那是是…」式破损。
    """
    idx = positive_flip_index(excerpt)
    if idx <= 0:
        return None
    # 肯定项前面若带「而是」，把「而」一并去掉
    head_cut = idx - 1 if idx >= 1 and excerpt[idx - 1] == '而' else idx
    if head_cut <= 0:
        return None
    body = excerpt[idx + 1:]  # 去掉肯定项自身的「是」
    if not body:
        return None
    stripped = prefix.rstrip()
    if not stripped or stripped[-1] in '。！？；：!?':
        return prefix, '那是' + body
    if stripped[-1] in '，,':
        # 仅当逗号前是短名词短语时才合并成「X是B」；
        # 若前面是完整分句（含谓语），保留逗号并补主语「那是」，避免「脚踩在地面上是表面」式粘连
        last = stripped[:-1].split('。')[-1].split('，')[-1]
        if len(last) <= 12 and not re.search(r'[了着过在是有变看听走踩扫说想动停来去]', last):
            return stripped[:-1], '是' + body
        return prefix, '那是' + body
    return prefix, '是' + body


def rewrite_reverse_not_is(prefix: str, excerpt: str) -> tuple[str, str] | None:
    """「是A，不是B…是C」：保留最后的肯定项，去掉中间的否定清单。"""
    hits = [m.start() for m in re.finditer(r'(?<!不)是', excerpt)]
    if len(hits) < 2:
        return None
    body = excerpt[hits[-1] + 1:]
    if not body:
        return None
    stripped = prefix.rstrip()
    if not stripped or stripped[-1] in '。！？；：!?':
        return prefix, '那是' + body
    return prefix, '是' + body


def rewrite_em_dash(text: str) -> str:
    """按功能改写引号外破折号：插入说明→逗号，独立分句→句号。

    台词内破折号（拖长音）属口语 register，检测器本就豁免，这里也不动。
    """
    out_lines = []
    for line in text.split('\n'):
        if VOLUME_END_RE.match(line.strip()) or ('——' not in line and '--' not in line):
            out_lines.append(line)
            continue
        # 直引号成对出现，偶数段为叙述层；台词层原样保留
        parts = line.split('"')
        for i, part in enumerate(parts):
            if i % 2:
                continue
            part = re.sub(r'--+', '——', part)

            def repl(m):
                after = part[m.end():m.end() + 12]
                return '。' if re.match(r'^[^，。！？]{6,}[，。]', after) else '，'
            parts[i] = re.sub(r'——+', repl, part)
        out_lines.append('"'.join(parts))
    return '\n'.join(out_lines)


def build_plan(findings: list[dict]) -> tuple[dict, list[dict]]:
    """按文件聚合 blocking 命中，生成改写计划。"""
    plan = collections.defaultdict(list)
    unfixed = []
    for f in findings:
        if f['severity'] != 'blocking':
            continue
        rec = {
            'line': f['line'], 'column': f['column'],
            'type': f['type'], 'excerpt': f['excerpt'],
        }
        if f['type'] == 'em-dash':
            continue  # 由 rewrite_em_dash 统一按行处理
        if f['type'] not in ('not-is-comparison', 'reverse-not-is'):
            unfixed.append(dict(f))
            continue
        plan[f['file']].append(rec)
    return dict(plan), unfixed


def apply_line_fixes(path: str, hits: list[dict], dry_run: bool, samples: list[dict]) -> tuple[str, int, list[dict]]:
    """对单个文件按行精确改写，返回新文本、改写数、未处理命中。"""
    with open(path, encoding='utf-8') as fh:
        text = fh.read()
    lines = text.split('\n')
    changed = 0
    leftover = []
    # 同一行可能有多条命中，按列号倒序处理，避免偏移漂移
    by_line = collections.defaultdict(list)
    for h in hits:
        by_line[h['line']].append(h)
    for lineno in sorted(by_line, reverse=True):
        idx = lineno - 1
        if idx < 0 or idx >= len(lines):
            leftover.extend(by_line[lineno])
            continue
        line = lines[idx]
        # 从右往左替换，避免同行多命中时偏移漂移
        for h in sorted(by_line[lineno], key=lambda x: x['column'], reverse=True):
            excerpt = h['excerpt']
            pos = h['column'] - 1
            if pos < 0 or line[pos:pos + len(excerpt)] != excerpt:
                pos = line.find(excerpt)
            if pos < 0:
                leftover.append(dict(h, file=path))
                continue
            prefix = line[:pos]
            if h['type'] == 'not-is-comparison':
                result = rewrite_not_is(prefix, excerpt)
            else:
                result = rewrite_reverse_not_is(prefix, excerpt)
            if result is None:
                leftover.append(dict(h, file=path))
                continue
            new_prefix, replacement = result
            new_line = new_prefix + replacement + line[pos + len(excerpt):]
            # 自检：不得出现「，是」黏连、双「是」、双句号、空引号等机械残句
            if re.search(r'，是[^，。]{0,4}。|是是|那是是|。。|""', new_line):
                leftover.append(dict(h, file=path))
                continue
            if len(samples) < 60:
                samples.append({'file': os.path.basename(path), 'line': lineno,
                                'type': h['type'], 'before': line[:170], 'after': new_line[:170]})
            line = new_line
            changed += 1
        lines[idx] = line
    new_text = '\n'.join(lines)
    if not dry_run and new_text != text:
        with open(path, 'w', encoding='utf-8', newline='') as fh:
            fh.write(new_text)
    return new_text, changed, leftover


def cmd_fix(args) -> None:
    """按 audit.json 执行改写；可多轮迭代直到 blocking 清零。"""
    os.makedirs(STATE_DIR, exist_ok=True)
    files = chapter_files()
    if not os.path.exists(AUDIT_PATH):
        print('缺少 audit.json，请先执行 scan', file=sys.stderr)
        return
    with open(AUDIT_PATH, encoding='utf-8') as fh:
        findings = json.load(fh)

    total_changed = 0
    all_leftover = []
    samples = []
    for round_no in range(1, args.rounds + 1):
        plan, unfixed = build_plan(findings)
        all_leftover.extend(unfixed)
        if not plan:
            print(f'第 {round_no} 轮：无需改写的条目')
            break
        round_changed = 0
        for path in sorted(plan):
            _, n, leftover = apply_line_fixes(path, plan[path], args.dry_run, samples)
            round_changed += n
            all_leftover.extend(leftover)
        # 破折号按行统一处理（独立于命中锚点）
        if not args.dry_run:
            for path in files:
                with open(path, encoding='utf-8') as fh:
                    text = fh.read()
                new_text = rewrite_em_dash(text)
                if new_text != text:
                    with open(path, 'w', encoding='utf-8', newline='') as fh:
                        fh.write(new_text)
        total_changed += round_changed
        print(f'第 {round_no} 轮：改写 {round_changed} 处，涉及 {len(plan)} 文件')
        if args.dry_run:
            break
        findings = run_checker(files)
        with open(AUDIT_PATH, 'w', encoding='utf-8') as fh:
            json.dump(findings, fh, ensure_ascii=False, indent=1)
        s = summarize(findings)
        print(f'  复验：blocking {s["blocking"]}，按类型 {s["by_type"]}')
        if s['blocking'] == 0:
            break

    with open(os.path.join(STATE_DIR, 'samples.json'), 'w', encoding='utf-8') as fh:
        json.dump(samples, fh, ensure_ascii=False, indent=1)
    with open(UNFIXED_PATH, 'w', encoding='utf-8') as fh:
        json.dump(all_leftover, fh, ensure_ascii=False, indent=1)
    print(f'累计改写 {total_changed} 处；待人工 {len(all_leftover)} 处；样例见 .workbuddy/optimization/samples.json')
    if args.dry_run:
        print('\n=== dry-run 改写样例（前 25 条）===')
        for s in samples[:25]:
            print(f'[{s["type"]}] {s["file"]}:{s["line"]}')
            print('  前:', s['before'][:150])
            print('  后:', s['after'][:150])


def cmd_verify(_args) -> None:
    """复验：重新扫描 + 字数/编码/章节标记完整性校验。"""
    files = chapter_files()
    findings = run_checker(files)
    s = summarize(findings)
    total_cjk = 0
    bad_encoding, bad_marker = [], []
    for path in files:
        raw = open(path, 'rb').read()
        if raw.startswith(b'\xef\xbb\xbf'):
            bad_encoding.append(path)
        text = raw.decode('utf-8')
        total_cjk += cjk_count(text)
        if cjk_count(text) < 3000:
            bad_marker.append((path, cjk_count(text)))
    print(json.dumps({
        **s,
        'chapter_count': len(files),
        'total_cjk': total_cjk,
        'bom_files': len(bad_encoding),
        'under_3000_cjk': len(bad_marker),
    }, ensure_ascii=False, indent=2))
    with open(os.path.join(STATE_DIR, 'verify.json'), 'w', encoding='utf-8') as fh:
        json.dump({'summary': s, 'total_cjk': total_cjk,
                   'bom_files': bad_encoding, 'under_3000_cjk': bad_marker},
                  fh, ensure_ascii=False, indent=1)


def main() -> None:
    parser = argparse.ArgumentParser(description='全库一次性优化：scan / fix / verify')
    sub = parser.add_subparsers(dest='cmd', required=True)
    sub.add_parser('scan').set_defaults(func=cmd_scan)
    p_fix = sub.add_parser('fix')
    p_fix.add_argument('--dry-run', action='store_true', help='只输出样例，不落盘')
    p_fix.add_argument('--rounds', type=int, default=3)
    p_fix.set_defaults(func=cmd_fix)
    sub.add_parser('verify').set_defaults(func=cmd_verify)
    args = parser.parse_args()
    os.makedirs(STATE_DIR, exist_ok=True)
    args.func(args)


if __name__ == '__main__':
    main()
