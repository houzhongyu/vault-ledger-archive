#!/usr/bin/env python3
"""Generate 100% synthetic, zero-real-PII private NAS fixtures (TXT, real PDF, real PNG receipts) in demo_nas/."""

from __future__ import annotations

import shutil
import zlib
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, PngImagePlugin

ROOT = Path(__file__).resolve().parent.parent
DEMO_ROOT = ROOT / "demo_nas"


def _load_cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/Library/Fonts/STHeiti Medium.ttc",
        "/Library/Fonts/STHeiti Light.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
        "/System/Library/Fonts/PingFang.ttc",
    ]
    for c in candidates:
        p = Path(c)
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _write_minimal_pdf(dest: Path, title: str, utf8_lines: list[str]) -> None:
    """Create a standards-compliant PDF 1.4 file with UTF-16BE Info & FlateDecode text stream."""
    joined = "\n".join(utf8_lines)
    hex_payload = ("feff" + joined.encode("utf-16-be").hex()).upper().encode("ascii")
    # ASCII visible preview lines in stream + UTF-16BE hex string for deterministic stdlib extraction
    stream_plain = (
        b"BT\n/F1 12 Tf\n48 760 Td\n"
        + b"(VaultLedger Synthetic VAT Electronic Invoice PDF Sample) Tj\n"
        + b"0 -22 Td\n"
        + b"<"
        + hex_payload
        + b"> Tj\nET\n"
    )
    compressed = zlib.compress(stream_plain)
    title_hex = ("feff" + title.encode("utf-16-be").hex()).upper().encode("ascii")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n",
        (
            f"4 0 obj\n<< /Length {len(compressed)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
            + compressed
            + b"\nendstream\nendobj\n"
        ),
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        b"6 0 obj\n<< /Title <" + title_hex + b"> /Producer (VaultLedger Fixture Builder) >>\nendobj\n",
    ]

    buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R /Info 6 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    dest.write_bytes(bytes(buf))


def _render_receipt_png(dest: Path, header: str, lines: list[str], ocr_text: str, accent: tuple[int, int, int]) -> None:
    """Render a realistic synthetic receipt/invoice PNG and embed local OCR metadata in PNG iTXt."""
    w, h = 920, 620
    img = Image.new("RGB", (w, h), (250, 247, 240))
    draw = ImageDraw.Draw(img)

    # Outer frame & subtle paper border
    draw.rectangle([24, 24, w - 24, h - 24], outline=(196, 186, 168), width=2, fill=(255, 253, 248))
    draw.rectangle([24, 24, w - 24, 96], fill=accent)

    f_head = _load_cjk_font(28)
    f_body = _load_cjk_font(22)
    f_foot = _load_cjk_font(16)

    draw.text((48, 46), header, fill=(255, 255, 255), font=f_head)
    y = 128
    for line in lines:
        draw.text((52, y), line, fill=(28, 38, 33), font=f_body)
        y += 44

    # Synthetic oval red/green stamp
    draw.ellipse([w - 250, h - 210, w - 70, h - 90], outline=(185, 52, 42), width=3)
    draw.text((w - 215, h - 165), "合成测试专用章", fill=(185, 52, 42), font=f_foot)
    draw.text((48, h - 58), "VaultLedger 100% 合成虚构示例影像（零真实个人隐私）", fill=(110, 120, 114), font=f_foot)

    meta = PngImagePlugin.PngInfo()
    meta.add_itxt("ocr_text", ocr_text)
    img.save(dest, format="PNG", pnginfo=meta)


def _render_landscape_png(dest: Path) -> None:
    """Render a non-voucher scenic sunset image to verify photo-agent filtering."""
    w, h = 640, 400
    img = Image.new("RGB", (w, h), (242, 188, 134))
    draw = ImageDraw.Draw(img)
    for y in range(h):
        if y < 250:
            r = int(248 - y * 0.25)
            g = int(196 - y * 0.35)
            b = int(132 + y * 0.12)
        else:
            r = int(42 + (y - 250) * 0.1)
            g = int(78 + (y - 250) * 0.15)
            b = int(102 + (y - 250) * 0.12)
        draw.line([(0, y), (w, y)], fill=(r, g, b))
    draw.ellipse([270, 180, 370, 280], fill=(255, 232, 170))
    meta = PngImagePlugin.PngInfo()
    meta.add_itxt("ocr_text", "非票据：海边日落风景照，旅行合影，无发票或合同信息。")
    img.save(dest, format="PNG", pnginfo=meta)


def generate_all(target_root: Path = DEMO_ROOT) -> None:
    if target_root.exists():
        shutil.rmtree(target_root)
    docs_dir = target_root / "inbox_docs"
    album_dir = target_root / "mobile_album_backup"
    docs_dir.mkdir(parents=True, exist_ok=True)
    album_dir.mkdir(parents=True, exist_ok=True)

    # 1. Contract matched cross-modally by 1 doc invoice (¥6,000) + 1 album photo paper invoice (¥6,000) = ¥12,000!
    (docs_dir / "2026_云帆设计_季度服务合同.txt").write_text(
        """文档标题：品牌官网改版季度服务合同
合同编号：HT-2026-YF-018
甲方：林知行个人工作室
乙方：星屿云帆设计工作室
关联项目：品牌官网改版2026
签署日期：2026-09-01
到期日期：2027-03-01
合同总金额：¥12,000.00
付款约定：分两期各支付 ¥6,000.00，每期开具对应发票。
""",
        encoding="utf-8",
    )

    inv1_content = """文档标题：增值税电子普通发票（第1期）
发票号码：26442000202609150001
开票日期：2026-09-15
销售方名称：星屿云帆设计工作室
购买方名称：林知行个人工作室
关联项目：品牌官网改版2026
价税合计：¥6,000.00
税额：¥174.76
"""
    (docs_dir / "2026_电子发票_云帆设计_第1期.txt").write_text(inv1_content, encoding="utf-8")
    # Exact duplicate copy to test SHA-256 deduplication without double-counting
    (docs_dir / "2026_电子发票_云帆设计_第1期_副本.txt").write_text(inv1_content, encoding="utf-8")

    # 2. Contract with ¥-300 discrepancy AND urgent 30-day renewal expiry alert (2026-12-20)
    (docs_dir / "2026_星海物业_年度办公租赁合同.txt").write_text(
        """文档标题：年度独立工位办公租赁合同
合同编号：HT-2026-XH-004
甲方：林知行个人工作室
出租方：晴湾星海物业服务有限公司
关联项目：南山共享工位租赁2026
签署日期：2025-12-20
合同到期日：2026-12-20
合同总金额：¥24,000.00
收款账号：6222020200012348821
""",
        encoding="utf-8",
    )

    (docs_dir / "2026_电子发票_星海物业_租金_差额.txt").write_text(
        """文档标题：增值税电子普通发票（办公租金）
发票号码：26442000202601100088
开票日期：2026-01-10
销售方名称：晴湾星海物业服务有限公司
购买方名称：林知行个人工作室
关联项目：南山共享工位租赁2026
价税合计：¥23,700.00
税额：¥1,128.57
备注：实开发票金额较合同少 300.00 元，待核对物业折扣说明。
""",
        encoding="utf-8",
    )

    # 3. Contract missing invoice (缺票预警)
    (docs_dir / "2026_设备采购合同_尚未开票.txt").write_text(
        """文档标题：企业级硬盘与UPS采购合同
合同编号：HT-2026-CG-077
甲方：林知行个人工作室
乙方：深港数储科技商行
关联项目：工作室冷备阵列升级
签署日期：2026-10-28
到期日期：2027-10-28
合同总金额：¥8,500.00
""",
        encoding="utf-8",
    )

    # 4. Real PDF invoice (orphan invoice without contract -> 孤立票据 + PDF stream extraction)
    _write_minimal_pdf(
        docs_dir / "2026_电子发票_PDF原生文本样本.pdf",
        title="增值税电子普通发票-青禾办公耗材",
        utf8_lines=[
            "文档标题：增值税电子普通发票（办公耗材）",
            "发票号码：26442000202611020319",
            "开票日期：2026-11-02",
            "销售方名称：青禾办公耗材有限公司",
            "关联项目：日常打印纸与墨盒采购",
            "价税合计：¥860.00",
            "税额：¥98.94",
        ],
    )

    # 5. Certificate & warranty expiry memo with synthetic test PII (validates automatic redaction + urgent expiry!)
    (docs_dir / "2026_护照与家用NAS延保凭证.txt").write_text(
        """文档标题：个人护照换发与家用存储延保凭证
证件类型：护照及延保凭证
机构名称：出入境证件合成示例中心
证件编号：E12345689
关联身份证号：11010119900101001X
联系手机号：13800138901
签发日期：2016-12-18
有效期至：2026-12-18
备注：合成测试数据，核验报告中必须自动掩码脱敏。
""",
        encoding="utf-8",
    )

    # 6. Unconfirmable broken scan (validates never fabricating missing amounts!)
    (docs_dir / "2026_模糊扫描记录_待核验.txt").write_text(
        """扫描页残缺，画面反光无法识别开票主体与金额，仅见角落字样。
""",
        encoding="utf-8",
    )

    # 7. Mobile album backup photo #1: Paper invoice for Phase 2 of 云帆设计 (¥6,000.00 -> completes cross-modal match!)
    ocr_p2 = """文档标题：纸质增值税普通发票拍照（第2期）
发票号码：26442000202611080002
开票日期：2026-11-08
销售方名称：星屿云帆设计工作室
关联项目：品牌官网改版2026
价税合计：¥6,000.00
税额：¥174.76"""
    _render_receipt_png(
        album_dir / "IMG_20261108_云帆设计_第2期纸质发票拍照.png",
        header="增值税普通发票（纸质联拍照 · 合成样本）",
        lines=[
            "发票号码：26442000202611080002    开票日期：2026-11-08",
            "销售方：星屿云帆设计工作室",
            "购买方：林知行个人工作室",
            "项目名称：品牌官网改版2026（第2期尾款）",
            "价税合计：¥6,000.00    税额：¥174.76",
            "来源：手机相册自动同步至 NAS 相册目录",
        ],
        ocr_text=ocr_p2,
        accent=(14, 122, 75),
    )

    # 8. Mobile album backup photo #2: Medical checkup receipt screenshot with urgent reimbursement deadline
    ocr_med = """文档标题：年度体检医疗收据截图
收据编号：SJ-2026-1115-09
单据日期：2026-11-15
收款单位：明康健康体检中心
关联项目：2026年度体检报销
实付金额：¥1,280.00
报销截止日期：2026-12-15"""
    _render_receipt_png(
        album_dir / "IMG_20261115_体检中心收据截图.png",
        header="电子医疗体检收据截图（相册备份 · 合成样本）",
        lines=[
            "收据编号：SJ-2026-1115-09    日期：2026-11-15",
            "收款单位：明康健康体检中心",
            "费用项目：2026年度体检报销",
            "实付金额：¥1,280.00",
            "报销截止日期：2026-12-15（临期提醒测试）",
        ],
        ocr_text=ocr_med,
        accent=(42, 92, 130),
    )

    # 9. Non-voucher scenic photo (verifies photo-agent ignores irrelevant lifestyle photos!)
    _render_landscape_png(album_dir / "IMG_20261120_海边日落风景照.png")

    print(f"Generated synthetic NAS fixtures in {target_root}:")
    for p in sorted(target_root.rglob("*")):
        if p.is_file():
            print(f"  - {p.relative_to(target_root).as_posix()} ({p.stat().st_size} bytes)")


if __name__ == "__main__":
    generate_all()
