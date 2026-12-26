"""Generate read-only V3 prompts. All calculations run on the local computer."""
import argparse, datetime, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "skills/flight-report/references/extraction-prompt.txt"

V3 = TEMPLATE.parent / "qianrang-v3"


def template(key):
    return next(V3.glob(key + "*.txt")).read_text("utf-8").strip()


def build(start, end):
    a, b = map(datetime.date.fromisoformat, (start, end))
    if a > b:
        raise ValueError("起始日期不能晚于结束日期")
    return (
        template("00-首次")
        .replace("开始日期=最早", f"开始日期={a}")
        .replace("结束日期=最新", f"结束日期={b}")
        .encode("utf-8")
    )


def read_rows(path):
    header = template("00-增量").splitlines()[-1].split("\t")
    rows = {}
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        for i, line in enumerate(f, 1):
            row = line.rstrip("\r\n").split("\t")
            if not line.strip():
                continue
            if i == 1:
                if row != header:
                    raise ValueError("需要历史列表的完整15列表头")
                continue
            if row == header:
                continue
            if len(row) != 15 or not row[0].isascii() or not row[0].isdigit():
                raise ValueError(f"第{i}行列数或编号错误")
            if datetime.date.fromisoformat(row[1]).isoformat() != row[1]:
                raise ValueError(f"第{i}行日期错误")
            if row[0] in rows and rows[row[0]] != row:
                raise ValueError(f"第{i}行与已有编号冲突，请先核对")
            rows[row[0]] = row
    if not rows:
        raise ValueError("未读到行程，首次使用请查看首次全量模板")
    return list(rows.values())


def generate(key, path, last=None, end=None, days=7, source="全部"):
    data = read_rows(path)
    if key == "00":
        if not last or not end or last > end or days < 0:
            raise ValueError("请核对上次完成日、截止日和回查天数")
        start = last - datetime.timedelta(days=days)
        data = [r for r in data if start.isoformat() <= r[1] <= end.isoformat()]
        s = (
            template("00-增量")
            .replace("开始日期=待填", "开始日期=" + str(start))
            .replace("结束日期=待填", "结束日期=" + str(end))
        )
    else:
        if key not in ("01", "02", "03"):
            raise ValueError("无效批次")
        s = template(key + "-").replace("补查来源=全部", "补查来源=" + source)
        # Details need only the five identity fields, even for a full archive.
        s = s.rsplit("\n", 1)[0] + "\n" + "\t".join(s.splitlines()[-1].split("\t")[:5])
        data = [r[:5] for r in data]
    return s + "\n" + ("\n".join("\t".join(r) for r in data) or "无") + "\n"


def annual_prompt(year):
    datetime.date(year, 1, 1)
    template = ROOT / "skills/flight-video/references/annual-report-prompt.txt"
    return template.read_text("utf-8").replace("{{YEAR}}", str(year)).encode("utf-8")


def main():
    p = argparse.ArgumentParser(description="生成指定日期范围的航班提示词，或指定年份的年度补充提示词")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--batch", choices=["00", "01", "02", "03"])
    mode.add_argument("--full", action="store_true")
    mode.add_argument("--statistics", nargs=2, metavar=("START", "END"))
    mode.add_argument("--track", nargs=2, metavar=("TRIP", "ARRAY"))
    mode.add_argument("--annual-topic", type=int, choices=range(1, 11))
    p.add_argument("--year", type=int)
    p.add_argument("--tsv")
    p.add_argument("--last", type=datetime.date.fromisoformat)
    p.add_argument("--end", type=datetime.date.fromisoformat, dest="until")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--source", default="全部")
    mode.add_argument("--from", dest="start")
    mode.add_argument("--annual-year", type=int)
    p.add_argument("--through", dest="end")
    p.add_argument("--output", required=True)
    args = p.parse_args()
    if (args.start is not None) != (args.end is not None):
        p.error("--from 和 --through 必须配对，不能与 --annual-year 混用")
    if args.batch:
        if not args.tsv or not args.source.isprintable():
            p.error("需要 --tsv 和有效的来源")
        text = generate(
            args.batch, args.tsv, args.last, args.until, args.days, args.source
        ).encode()
    elif args.full:
        text = template("00-首次").encode()
    elif args.statistics:
        a, b = map(datetime.date.fromisoformat, args.statistics)
        if a > b:
            p.error("日期范围无效")
        text = (
            template("04")
            .replace("开始日期=待填", f"开始日期={a}")
            .replace("结束日期=待填", f"结束日期={b}")
            .encode()
        )
    elif args.annual_topic or args.track:
        if not args.year or not 1 <= args.year <= 9999:
            p.error("请指定 --year")
        prefix = f"仅查询本人 {args.year} 年年度盘点，年份不符或无法确认时停止。"
        if args.track:
            import re

            trip, name = args.track
            if not re.fullmatch(r"trip-[0-9]+", trip) or not re.fullmatch(
                "[a-zA-Z][a-zA-Z0-9_]*", name
            ):
                p.error("请核对行程和数组名")
            body = (
                template("06")
                .replace("trip-3", trip)
                .replace("actualTrack", name)
                .replace("当前年度", "指定年度")
            )
        else:
            body = template("05").replace("默认从第一项开始", f"本次指定第{args.annual_topic}项")
        text = (prefix + body).encode()
    elif args.annual_year is not None:
        text = annual_prompt(args.annual_year)
    else:
        text = build(args.start, args.end)
    output = Path(args.output).resolve()
    if output.exists():
        raise ValueError("提示词输出已存在；请选择新文件")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as target:
        target.write(text)
    print(str(output))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    try:
        main()
    except (ValueError, OSError) as error:
        print("FlightAtlas: " + str(error), file=sys.stderr)
        sys.exit(2)
