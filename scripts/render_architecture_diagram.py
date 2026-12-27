from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "运营星智能体系统实现架构图.png"
SCALE = 2
WIDTH = 1600
HEIGHT = 1200


def sc(value: int | float) -> int:
    return int(round(value * SCALE))


def load_font(bold: bool = False) -> ImageFont.FreeTypeFont:
    candidates = [
        Path("C:/Windows/Fonts/msyhbd.ttc" if bold else "C:/Windows/Fonts/msyh.ttc"),
        Path("C:/Windows/Fonts/simhei.ttf"),
    ]
    for candidate in candidates:
        if candidate.exists():
            return ImageFont.truetype(str(candidate), sc(26))
    return ImageFont.load_default()


FONT = load_font()
BOLD_FONT = load_font(bold=True)


def text_lines(draw: ImageDraw.ImageDraw, text: str, max_width: int, font: ImageFont.ImageFont) -> list[str]:
    result: list[str] = []
    for raw_line in text.split("\n"):
        current = ""
        for char in raw_line:
            candidate = current + char
            if current and draw.textbbox((0, 0), candidate, font=font)[2] > max_width:
                result.append(current)
                current = char
            else:
                current = candidate
        result.append(current)
    return result


def centered_text(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    text: str,
    *,
    fill: str,
    font: ImageFont.ImageFont = FONT,
    padding: int = 14,
) -> None:
    x1, y1, x2, y2 = map(sc, box)
    lines = text_lines(draw, text, x2 - x1 - sc(padding * 2), font)
    line_height = draw.textbbox((0, 0), "运营Ag", font=font)[3] + sc(5)
    total_height = line_height * len(lines) - sc(5)
    y = y1 + max(0, (y2 - y1 - total_height) // 2)
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        x = x1 + (x2 - x1 - (bbox[2] - bbox[0])) // 2
        draw.text((x, y), line, fill=fill, font=font)
        y += line_height


def band(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], title: str) -> None:
    x1, y1, x2, y2 = map(sc, box)
    draw.rounded_rectangle((x1, y1, x2, y2), radius=sc(12), fill="#FFFFFF", outline="#94A3B8", width=sc(2))
    draw.rounded_rectangle((x1, y1, x2, y1 + sc(40)), radius=sc(12), fill="#F8FAFC", outline="#94A3B8", width=sc(2))
    draw.rectangle((x1, y1 + sc(28), x2, y1 + sc(40)), fill="#F8FAFC")
    draw.line((x1, y1 + sc(40), x2, y1 + sc(40)), fill="#94A3B8", width=sc(2))
    draw.text((x1 + sc(14), y1 + sc(4)), title, fill="#111827", font=BOLD_FONT)


def node(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    text: str,
    fill: str,
    outline: str,
    color: str,
    *,
    cylinder: bool = False,
) -> None:
    x1, y1, x2, y2 = map(sc, box)
    if cylinder:
        cap = sc(20)
        draw.rectangle((x1, y1 + cap // 2, x2, y2 - cap // 2), fill=fill)
        draw.ellipse((x1, y1, x2, y1 + cap), fill=fill, outline=outline, width=sc(2))
        draw.ellipse((x1, y2 - cap, x2, y2), fill=fill, outline=outline, width=sc(2))
        draw.line((x1, y1 + cap // 2, x1, y2 - cap // 2), fill=outline, width=sc(2))
        draw.line((x2, y1 + cap // 2, x2, y2 - cap // 2), fill=outline, width=sc(2))
    else:
        draw.rounded_rectangle((x1, y1, x2, y2), radius=sc(10), fill=fill, outline=outline, width=sc(2))
    centered_text(draw, box, text, fill=color)


def arrow(
    draw: ImageDraw.ImageDraw,
    points: list[tuple[int, int]],
    *,
    color: str = "#475569",
    dashed: bool = False,
) -> None:
    pts = [(sc(x), sc(y)) for x, y in points]
    if dashed:
        for start, end in zip(pts, pts[1:]):
            x1, y1 = start
            x2, y2 = end
            length = abs(x2 - x1) + abs(y2 - y1)
            if length == 0:
                continue
            dash = sc(10)
            gap = sc(7)
            travelled = 0
            while travelled < length:
                segment_end = min(travelled + dash, length)
                if x1 == x2:
                    sy = y1 + (1 if y2 >= y1 else -1) * travelled
                    ey = y1 + (1 if y2 >= y1 else -1) * segment_end
                    draw.line((x1, sy, x2, ey), fill=color, width=sc(2))
                else:
                    sx = x1 + (1 if x2 >= x1 else -1) * travelled
                    ex = x1 + (1 if x2 >= x1 else -1) * segment_end
                    draw.line((sx, y1, ex, y2), fill=color, width=sc(2))
                travelled += dash + gap
    else:
        draw.line(pts, fill=color, width=sc(2), joint="curve")

    x1, y1 = pts[-2]
    x2, y2 = pts[-1]
    size = sc(10)
    if x2 > x1:
        triangle = [(x2, y2), (x2 - size, y2 - size // 2), (x2 - size, y2 + size // 2)]
    elif x2 < x1:
        triangle = [(x2, y2), (x2 + size, y2 - size // 2), (x2 + size, y2 + size // 2)]
    elif y2 > y1:
        triangle = [(x2, y2), (x2 - size // 2, y2 - size), (x2 + size // 2, y2 - size)]
    else:
        triangle = [(x2, y2), (x2 - size // 2, y2 + size), (x2 + size // 2, y2 + size)]
    draw.polygon(triangle, fill=color)


def edge_label(draw: ImageDraw.ImageDraw, position: tuple[int, int], text: str, color: str) -> None:
    x, y = map(sc, position)
    bbox = draw.textbbox((x, y), text, font=FONT)
    pad = sc(4)
    draw.rounded_rectangle(
        (bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad),
        radius=sc(4),
        fill="#FFFFFF",
    )
    draw.text((x, y), text, fill=color, font=FONT)


def main() -> None:
    image = Image.new("RGB", (sc(WIDTH), sc(HEIGHT)), "#FFFFFF")
    draw = ImageDraw.Draw(image)

    centered_text(draw, (40, 20, 1560, 70), "运营星智能体系统实现架构图", fill="#111827", font=BOLD_FONT)
    band(draw, (40, 90, 1560, 240), "交互层")
    band(draw, (40, 270, 1560, 525), "API 与智能体控制层")
    band(draw, (40, 555, 1560, 765), "任务与数据层")
    band(draw, (40, 795, 1560, 1145), "异步执行与外部自动化层")

    arrows = [
        ([(370, 180), (420, 180), (475, 180)], "#475569", False),
        ([(593, 225), (593, 250), (240, 250), (240, 330)], "#2563EB", False),
        ([(1255, 225), (1255, 250), (1535, 250), (1535, 300), (410, 300), (410, 370), (390, 370)], "#7C3AED", False),
        ([(390, 358), (425, 358), (455, 358)], "#475569", False),
        ([(785, 382), (818, 382), (850, 382)], "#475569", False),
        ([(1180, 370), (1212, 370), (1245, 370)], "#9333EA", False),
        ([(240, 410), (240, 425), (515, 425), (515, 435)], "#475569", False),
        ([(1380, 420), (1380, 470), (1360, 470), (1330, 470)], "#9333EA", False),
        ([(515, 505), (515, 540), (290, 540), (290, 625)], "#475569", False),
        ([(1115, 505), (1115, 540), (755, 540), (755, 625)], "#475569", False),
        ([(960, 675), (990, 675), (1020, 675)], "#16A34A", False),
        ([(490, 675), (515, 675), (515, 600), (1290, 600), (1290, 675), (1320, 675)], "#DC2626", False),
        ([(240, 855), (240, 780), (170, 780), (170, 725)], "#D97706", False),
        ([(1320, 735), (1300, 735), (1300, 895), (835, 895), (805, 895)], "#DC2626", False),
        ([(805, 895), (838, 895), (870, 895)], "#475569", False),
        ([(1045, 945), (1045, 970), (860, 970), (860, 995)], "#7C3AED", False),
        ([(1220, 895), (1252, 895), (1285, 895)], "#059669", False),
        ([(1400, 945), (1400, 975), (1080, 975), (1080, 1030), (1050, 1030)], "#059669", False),
        ([(1050, 1045), (1120, 1045), (1190, 1045)], "#111827", False),
        ([(442, 995), (442, 780), (755, 780), (755, 725)], "#0284C7", True),
    ]
    for points, color, dashed in arrows:
        arrow(draw, points, color=color, dashed=dashed)

    node(draw, (90, 145, 370, 215), "运营人员", "#E0F2FE", "#0284C7", "#0C4A6E")
    node(draw, (475, 135, 945, 225), "Vue 3 Web 控制台\n任务 内容 分析 ECharts", "#DBEAFE", "#2563EB", "#1E3A8A")
    node(draw, (1050, 135, 1460, 225), "浏览器插件\n分析数据导出", "#EDE9FE", "#7C3AED", "#4C1D95")
    node(draw, (90, 330, 390, 410), "FastAPI\nREST 与 SSE", "#D1FAE5", "#059669", "#065F46")
    node(draw, (455, 330, 785, 410), "JWT 与 RBAC\n账号级数据范围", "#ECFDF5", "#10B981", "#065F46")
    node(draw, (850, 330, 1180, 410), "审批 审计 风控\n写操作二次校验", "#FEF3C7", "#D97706", "#78350F")
    node(draw, (1245, 320, 1515, 420), "Supervisor 路由\n专项 Agent", "#F3E8FF", "#9333EA", "#581C87")
    node(draw, (300, 435, 730, 505), "业务服务层\n账号 角色 内容 任务 分析", "#F1F5F9", "#64748B", "#334155")
    node(draw, (900, 435, 1330, 505), "事实查询工具\n结构化结果与来源校验", "#F1F5F9", "#64748B", "#334155")
    node(draw, (90, 625, 490, 725), "TaskTemplate 与 Task\n状态机 幂等 重试 取消", "#DBEAFE", "#2563EB", "#1E3A8A")
    node(draw, (550, 625, 960, 725), "内容 分析 指标 审计\nSQLAlchemy 与 Alembic", "#E0F2FE", "#0284C7", "#0C4A6E")
    node(draw, (1020, 615, 1270, 735), "SQLite 开发\nPostgreSQL 生产", "#DCFCE7", "#16A34A", "#166534", cylinder=True)
    node(draw, (1320, 615, 1520, 735), "Redis\nBroker 账号锁\n紧急停止", "#FEE2E2", "#DC2626", "#7F1D1D", cylinder=True)
    node(draw, (90, 855, 390, 935), "内置 Scheduler\n到期模板物化", "#FEF3C7", "#D97706", "#78350F")
    node(draw, (455, 845, 805, 945), "Celery Worker\ndefault 与 browser 队列", "#DBEAFE", "#2563EB", "#1E3A8A")
    node(draw, (870, 845, 1220, 945), "工具注册与 Adapter\n参数快照 结果回写", "#EDE9FE", "#7C3AED", "#4C1D95")
    node(draw, (1285, 845, 1515, 945), "BitBrowser API\nSelenium CDP", "#D1FAE5", "#059669", "#065F46")
    node(draw, (290, 995, 1050, 1095), "项目内自动化工具\n发帖 回复 互动 采集", "#F1F5F9", "#64748B", "#334155")
    node(draw, (1190, 995, 1515, 1095), "X 多账号\n自有内容与竞品数据", "#111827", "#111827", "#FFFFFF")

    edge_label(draw, (300, 235), "REST 与 SSE", "#2563EB")
    edge_label(draw, (1335, 250), "JSON 导入", "#7C3AED")
    edge_label(draw, (870, 567), "投递与锁", "#DC2626")
    edge_label(draw, (940, 800), "队列消费", "#DC2626")
    edge_label(draw, (480, 742), "结果与指标回写", "#0284C7")

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    image.save(OUTPUT, "PNG", optimize=True)
    print(OUTPUT)


if __name__ == "__main__":
    main()
