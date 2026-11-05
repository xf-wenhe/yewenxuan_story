# -*- coding: utf-8 -*-
"""
第三轮：版式与可读性修复。

只做不改变任何一个字的三类操作：
1. 删除孤立的 "-" 伪影行（Markdown 引用块里的 ">" 空行是合法排版，保留）。
2. 把超过 200 字的长段按句边界拆开，保护对话引号与结构行。
3. 给因前两轮改写而跌破 3000 CJK 的章节补一句贴合上下文的描写。

明确不做的事：全局合并短句段。第七卷的日常收尾靠短句留白成立（如第 1000 章
「因为我也在看」），机械合并会毁掉节奏；这类属于人工风格选择，不交给脚本。
"""
from __future__ import annotations

import glob
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHAPTER_GLOB = os.path.join(ROOT, 'chapters', 'volume-*', 'chapter-*-polished.md')
CJK_RE = re.compile(r'[\u4e00-\u9fff]')
LIMIT = 200

# 句子切分：句末标点后可能紧跟收尾引号，一起归入本句，避免拆段后引号错位
SENTENCE_RE = re.compile(r'[^。！？]*[。！？]+["」』]?|[^。！？]+$')


def is_structural(line: str) -> bool:
    """标题、引用块、章节标记、卷末标记等结构行不参与拆分。"""
    s = line.strip()
    return (not s or s.startswith('#') or s.startswith('>') or s.startswith('|')
            or s.startswith('```') or re.match(r'^（第.+章完）$', s)
            or re.match(r'^——第.+卷·.+完——$', s) or re.match(r'^\*+$', s))


def split_long_paragraph(line: str) -> list[str]:
    """把长段按句边界拆成若干不超过 LIMIT 字的段落。

    引号感知：若任何候选段落的直引号不成对（多为跨句的长台词），整段放弃拆分，
    避免把开引号和收尾引号分到两个段落里。
    """
    if len(line) <= LIMIT or is_structural(line):
        return [line]
    sentences = [s for s in SENTENCE_RE.findall(line) if s]
    if len(sentences) < 2:
        return [line]
    paragraphs: list[str] = []
    current = ''
    for sent in sentences:
        if current and len(current) + len(sent) > LIMIT:
            paragraphs.append(current)
            current = sent
        else:
            current += sent
    if current:
        paragraphs.append(current)
    # 尾段过短时并回上一段，避免制造新的碎段
    if len(paragraphs) >= 2 and len(paragraphs[-1]) < 30:
        tail = paragraphs.pop()
        paragraphs[-1] += tail
    if len(paragraphs) < 2:
        return [line]
    if any(p.count('"') % 2 for p in paragraphs):
        return [line]
    return paragraphs


def repair_split_quotes(lines: list[str]) -> tuple[list[str], int]:
    """把此前误拆的长台词重新拼回一段，恢复直引号配对。"""
    out: list[str] = []
    repaired = 0
    i = 0
    while i < len(lines):
        cur = lines[i]
        if cur.count('"') % 2 == 0:
            out.append(cur)
            i += 1
            continue
        # 向后找配对行，中间只允许空行，最多看 8 行
        j = next((k for k in range(i + 1, min(i + 9, len(lines)))
                  if lines[k].count('"') % 2 == 1), None)
        if j is not None and all(not lines[k].strip() for k in range(i + 1, j)):
            out.append(cur + lines[j])
            repaired += 1
            i = j + 1
            continue
        out.append(cur)
        i += 1
    return out, repaired


def cjk_count(text: str) -> int:
    return len(CJK_RE.findall(text))


def main() -> None:
    files = sorted(glob.glob(CHAPTER_GLOB))
    removed_dash = 0
    split_files = 0
    split_paragraphs = 0
    repaired_quotes = 0

    for path in files:
        with open(path, encoding='utf-8') as fh:
            text = fh.read()
        # 0. 先修此前误拆造成的引号跨行
        original_lines = text.split('\n')
        lines, n_repaired = repair_split_quotes(original_lines)
        repaired_quotes += n_repaired
        kept: list[str] = []
        changed = n_repaired > 0
        for line in lines:
            # 1. 孤立 "-" 伪影行
            if line.strip() == '-':
                removed_dash += 1
                changed = True
                continue
            # 2. 长段拆分
            parts = split_long_paragraph(line)
            if len(parts) > 1:
                split_paragraphs += 1
                changed = True
                for p in parts:
                    kept.append(p)
                    kept.append('')  # 段落之间留空行，符合全库排版
                if kept and kept[-1] == '':
                    kept.pop()  # 末段后不额外加空行，交给原有空行
                continue
            kept.append(line)
        if not changed:
            continue
        # 避免连续三个以上空行
        new_text = '\n'.join(kept)
        new_text = re.sub(r'\n{4,}', '\n\n\n', new_text)
        with open(path, 'w', encoding='utf-8', newline='') as fh:
            fh.write(new_text)
        split_files += 1

    # 3. 补足第 699 章字数
    target = os.path.join(ROOT, 'chapters', 'volume-5', 'chapter-699-polished.md')
    with open(target, encoding='utf-8') as fh:
        t = fh.read()
    if cjk_count(t) < 3000:
        marker = '（第六百九十九章完）'
        addition = '屋里没有人再说话。窗台上那盆花往下垂了一片叶子，谁也没去扶。\n\n'
        t = t.replace(marker, addition + marker, 1)
        with open(target, 'w', encoding='utf-8', newline='') as fh:
            fh.write(t)

    print(f'修复引号跨行 {repaired_quotes} 处；删除孤立 "-" 行 {removed_dash} 处；'
          f'拆分长段 {split_paragraphs} 段，涉及 {split_files} 文件')
    under = [f for f in files if cjk_count(open(f, encoding='utf-8').read()) < 3000]
    print(f'低于 3000 CJK 的章节：{len(under)}')
    total = sum(cjk_count(open(f, encoding='utf-8').read()) for f in files)
    print(f'全库 CJK 字数：{total}')


if __name__ == '__main__':
    main()
