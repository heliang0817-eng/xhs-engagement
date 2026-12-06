"""Legacy standalone card utility; the daily draft flow no longer creates fallback cards."""

import argparse
from html import escape
from pathlib import Path

TIPS = {
    "pronunciation": ["先确认孩子是否听懂", "一次只选一句练", "不把每个音都当考试"],
    "follow_reading": ["先听熟，再邀请开口", "从一句开始，不强迫整页", "保留不跟读的选择"],
    "persistence": ["先减量，再谈进阶", "卡住时允许回读旧书", "不用刷级速度证明效果"],
    "general": ["先看具体卡在哪一步", "把目标缩到今天能完成", "工具体验后再决定是否适合"],
}


def create_card(post, output_dir, run_date):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    pain = post.get("pain_point", "general")
    title = {"pronunciation": "发音卡点自查", "follow_reading": "开口卡点自查", "persistence": "坚持卡点自查"}.get(pain, "阅读卡点自查")
    tips = TIPS[pain]
    rows = []
    for index, tip in enumerate(tips, 1):
        y = 390 + (index - 1) * 150
        rows.append(f'<circle cx="150" cy="{y}" r="34" fill="#D95F43"/><text x="150" y="{y + 12}" text-anchor="middle" font-size="36" fill="#FFFFFF">{index}</text><text x="220" y="{y + 12}" font-size="38" fill="#292724">{escape(tip)}</text>')
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="1080" viewBox="0 0 1080 1080">
<rect width="1080" height="1080" rx="48" fill="#FFF8ED"/>
<text x="100" y="130" font-size="30" fill="#7A7067">牛津树阅读 · 家长自查卡</text>
<text x="100" y="240" font-size="64" font-weight="600" fill="#292724">{title}</text>
<line x1="100" y1="290" x2="980" y2="290" stroke="#E8DCCB" stroke-width="2"/>
{''.join(rows)}
<text x="100" y="920" font-size="28" fill="#7A7067">先解决具体困难，再决定是否需要工具</text>
<text x="100" y="990" font-size="24" fill="#9B9187">合成样例演示 · 非真实用户反馈 · {run_date}</text>
</svg>'''
    path = output_dir / f"{post['id']}.svg"
    path.write_text(svg, encoding="utf-8")
    return str(path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--id", default="demo-card")
    parser.add_argument("--pain", default="general", choices=list(TIPS))
    parser.add_argument("--output-dir", default="out/cards")
    parser.add_argument("--date", default="2026-12-04")
    args = parser.parse_args()
    path = create_card({"id": args.id, "pain_point": args.pain}, args.output_dir, args.date)
    print(path)


if __name__ == "__main__":
    main()
