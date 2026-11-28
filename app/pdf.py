from __future__ import annotations

from datetime import date
from html import escape
from io import BytesIO
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image as PdfImage, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


NAVY = colors.HexColor("#153E4A")
BLUE = colors.HexColor("#2A857F")
INK = colors.HexColor("#253449")
MUTED = colors.HexColor("#77869A")
PALE = colors.HexColor("#F2F6FC")
LINE = colors.HexColor("#E3EAF2")
TEAL = colors.HexColor("#268B78")


def _money(cents: int) -> str:
    amount = cents / 100
    return f"{amount:,.2f} €".replace(",", " ").replace(".", ",")


def build_comparison_quote_pdf(comparison: dict) -> bytes:
    """Build a client-facing comparison without exposing individual nightly rates."""
    output=BytesIO()
    doc=SimpleDocTemplate(output,pagesize=A4,rightMargin=18*mm,leftMargin=18*mm,topMargin=20*mm,bottomMargin=18*mm,title="Comparatif de devis Hôtel Azur",author="Hôtel Azur")
    base=getSampleStyleSheet()
    title=ParagraphStyle("AzCompareTitle",parent=base["Title"],fontName="Helvetica-Bold",fontSize=19,leading=23,textColor=NAVY,alignment=TA_LEFT,spaceAfter=4)
    normal=ParagraphStyle("AzCompareNormal",parent=base["Normal"],fontName="Helvetica",fontSize=9,leading=13,textColor=INK)
    small=ParagraphStyle("AzCompareSmall",parent=base["Normal"],fontName="Helvetica",fontSize=7.5,leading=10,textColor=MUTED)
    right=ParagraphStyle("AzCompareRight",parent=normal,alignment=TA_RIGHT)
    total_style=ParagraphStyle("AzCompareTotal",parent=base["Normal"],fontName="Helvetica-Bold",fontSize=10.5,leading=13,textColor=NAVY,alignment=TA_RIGHT)
    logo_path=Path(__file__).resolve().parent.parent/"web"/"azur-script-mark.png"
    logo=PdfImage(str(logo_path),width=31*mm,height=27.7*mm) if logo_path.is_file() else Paragraph("<b>HÔTEL AZUR</b>",title)
    brand=Table([[logo,Paragraph("<b>HÔTEL AZUR</b><br/><font size='8' color='#77869A'>CARNON · HÉRAULT</font>",normal),Paragraph("COMPARATIF DE DEVIS",right)]],colWidths=[38*mm,77*mm,55*mm])
    brand.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"MIDDLE"),("ALIGN",(2,0),(2,0),"RIGHT"),("BOTTOMPADDING",(0,0),(-1,-1),5)]))
    story=[brand,Spacer(1,5*mm),Paragraph("Comparatif de séjour",title),Paragraph(f"Proposition indicative · {date.today().strftime('%d/%m/%Y')}",small),Spacer(1,3*mm)]
    client=escape(str(comparison.get("client_name") or "Client"))
    story.extend([Paragraph(f"<b>À l’attention de {client}</b>",normal),Spacer(1,4*mm)])
    room_labels={"STANDARD":"Standard","SUPERIEURE":"Supérieure","SUITE_VUE_MER":"Suite Vue Mer"}
    for index,option in enumerate(comparison.get("options",[]),1):
        start=date.fromisoformat(option["arrival"]).strftime("%d/%m/%Y")
        end=date.fromisoformat(option["departure"]).strftime("%d/%m/%Y")
        if not option.get("pricing"):
            option_name=escape(str(option.get("label") or f"Du {start} au {end}"))
            block=Table([[Paragraph(f"<b>OPTION {index} · {option_name}</b>",normal)],[Paragraph("La configuration demandée n’est pas disponible sur cette période.",small)]],colWidths=[170*mm])
            block.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),PALE),("BOX",(0,0),(-1,-1),.6,LINE),("LEFTPADDING",(0,0),(-1,-1),9),("RIGHTPADDING",(0,0),(-1,-1),9),("TOPPADDING",(0,0),(-1,-1),7),("BOTTOMPADDING",(0,0),(-1,-1),7)]))
            story.extend([block,Spacer(1,3*mm)])
            continue
        p=option["pricing"]
        category=room_labels.get(p.get("room_type"),p.get("room_type",""))
        nights=int(p.get("nights") or (date.fromisoformat(option["departure"])-date.fromisoformat(option["arrival"])).days)
        rooms=int(p.get("rooms") or 1)
        average=round(int(p.get("room_subtotal_cents") or 0)/max(nights,1))
        option_name=escape(str(option.get("label") or f"Du {start} au {end}"))
        rows=[[Paragraph(f"<b>OPTION {index} · {option_name} · Du {start} au {end}</b><br/>{nights} nuitées · {rooms} chambre(s) · {escape(category)} · hébergement moyen {_money(average)}/nuit",normal),Paragraph("DISPONIBLE AU PLANNING",right)]]
        rows.append([Paragraph("Hébergement",normal),Paragraph(_money(int(p.get("room_subtotal_cents") or 0)),right)])
        if int(p.get("discount_cents") or 0):
            offer_label="Quatrième nuit offerte" if p.get("offer_choice")=="FOURTH_NIGHT" else "Avantage commercial"
            rows.append([Paragraph(offer_label,normal),Paragraph("− "+_money(int(p["discount_cents"])),right)])
        if int(p.get("breakfast_cents") or 0):
            rows.append([Paragraph("Petits-déjeuners",normal),Paragraph(_money(int(p["breakfast_cents"])),right)])
        if int(p.get("parking_cents") or 0):
            rows.append([Paragraph("Parking",normal),Paragraph(_money(int(p["parking_cents"])),right)])
        if p.get("taxes_cents") is not None:
            rows.append([Paragraph("Taxe de séjour",normal),Paragraph(_money(int(p["taxes_cents"])),right)])
        else:
            rows.append([Paragraph("Taxe de séjour",normal),Paragraph("À confirmer",right)])
        total=p.get("total_cents") if p.get("total_cents") is not None else p.get("total_cents_before_taxes")
        rows.append([Paragraph("TOTAL INDICATIF",normal),Paragraph(_money(int(total or 0)),total_style)])
        block=Table(rows,colWidths=[115*mm,55*mm])
        block.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),PALE),("BOX",(0,0),(-1,-1),.6,LINE),("LINEBELOW",(0,0),(-1,0),.5,LINE),("LINEABOVE",(0,-1),(-1,-1),1,BLUE),("VALIGN",(0,0),(-1,-1),"MIDDLE"),("LEFTPADDING",(0,0),(-1,-1),8),("RIGHTPADDING",(0,0),(-1,-1),8),("TOPPADDING",(0,0),(-1,-1),6),("BOTTOMPADDING",(0,0),(-1,-1),6)]))
        story.extend([block,Spacer(1,3*mm)])
        if p.get("offer_choice")=="UPGRADE":
            upgrade_label=room_labels.get(p.get("upgrade_room_type"),p.get("upgrade_room_type") or "catégorie supérieure")
            story.append(Paragraph(f"<b>SURCLASSEMENT PROPOSÉ</b><br/>Proposition sans supplément vers {escape(upgrade_label)}, sous réserve de confirmation finale par notre équipe.",small))
            story.append(Spacer(1,2*mm))
        elif p.get("offer_choice_required"):
            story.append(Paragraph("<b>CHOIX DE L’AVANTAGE À CONFIRMER</b><br/>Le total est indicatif avant arbitrage de l’offre commerciale; l’équipe confirmera l’option applicable.",small))
            story.append(Spacer(1,2*mm))
    story.extend([Spacer(1,3*mm),Paragraph("Ces montants sont indicatifs et établis selon les informations communiquées et le planning consulté à la date d’édition. Ils ne confirment ni ne bloquent une réservation. Les avantages commerciaux restent soumis à leurs conditions et à la confirmation finale de l’équipe.",small),Spacer(1,5*mm),Paragraph("Bien cordialement,<br/><b>L’équipe de réception de l’Hôtel Azur</b>",normal)])
    doc.build(story)
    return output.getvalue()


def build_quote_pdf(quote: dict) -> bytes:
    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=A4, rightMargin=18*mm, leftMargin=18*mm, topMargin=22*mm, bottomMargin=18*mm, title=f"Devis estimatif {quote['public_id']}", author="Hôtel Azur")
    base = getSampleStyleSheet()
    styles = {
        "title": ParagraphStyle("AzTitle", parent=base["Title"], fontName="Helvetica-Bold", fontSize=22, leading=26, textColor=NAVY, alignment=TA_LEFT, spaceAfter=2),
        "subtitle": ParagraphStyle("AzSub", parent=base["Normal"], fontName="Helvetica", fontSize=8, leading=11, textColor=MUTED),
        "section": ParagraphStyle("AzSection", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=10, leading=13, textColor=NAVY, spaceBefore=8, spaceAfter=7),
        "normal": ParagraphStyle("AzNormal", parent=base["Normal"], fontName="Helvetica", fontSize=9, leading=13, textColor=INK),
        "small": ParagraphStyle("AzSmall", parent=base["Normal"], fontName="Helvetica", fontSize=7.5, leading=10, textColor=MUTED),
        "bold": ParagraphStyle("AzBold", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=9, leading=12, textColor=INK),
        "right": ParagraphStyle("AzRight", parent=base["Normal"], fontName="Helvetica", fontSize=9, leading=12, textColor=INK, alignment=TA_RIGHT),
        "total": ParagraphStyle("AzTotal", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=NAVY, alignment=TA_RIGHT),
    }
    story = []
    logo_path=Path(__file__).resolve().parent.parent/"web"/"azur-script-mark.png"
    logo=PdfImage(str(logo_path),width=31*mm,height=27.7*mm) if logo_path.is_file() else Paragraph("<b>HÔTEL AZUR</b>",styles["title"])
    brand=Table([[logo,Paragraph("<b>HÔTEL AZUR</b><br/><font size='8' color='#77869A'>CARNON · HÉRAULT</font>",styles["normal"]),Paragraph("DEVIS ESTIMATIF",styles["right"])]],colWidths=[38*mm,77*mm,55*mm])
    brand.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"MIDDLE"),("ALIGN",(2,0),(2,0),"RIGHT"),("BOTTOMPADDING",(0,0),(-1,-1),5)]))
    story.extend([brand,Spacer(1,5*mm)])
    top = Table([[Paragraph("PROPOSITION DE SÉJOUR", styles["section"]), Paragraph(f"<b>{quote['public_id']}</b><br/>Émis le {date.today().strftime('%d/%m/%Y')}", styles["right"])]], colWidths=[105*mm, 65*mm])
    top.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),PALE),("BOX",(0,0),(-1,-1),.6,LINE),("VALIGN",(0,0),(-1,-1),"MIDDLE"),("LEFTPADDING",(0,0),(-1,-1),10),("RIGHTPADDING",(0,0),(-1,-1),10),("TOPPADDING",(0,0),(-1,-1),7),("BOTTOMPADDING",(0,0),(-1,-1),7)]))
    story.append(top)
    story.append(Paragraph("CLIENT & SÉJOUR", styles["section"]))
    client = escape(quote.get("client_name") or "Client à confirmer")
    email = escape(quote.get("client_email") or "Adresse à confirmer")
    stay = quote["pricing"]
    room_labels = {"STANDARD":"Standard", "SUPERIEURE":"Supérieure", "SUITE_VUE_MER":"Suite Vue Mer"}
    arrival = date.fromisoformat(quote["arrival"]).strftime("%d/%m/%Y")
    departure = date.fromisoformat(quote["departure"]).strftime("%d/%m/%Y")
    guest_label=f"{stay.get('adults', stay['guests'])} adulte(s) · {stay.get('children', 0)} enfant(s)"
    if stay.get("infants"):
        guest_label += f" · {stay['infants']} bébé(s) · lit bébé gratuit"
    info = Table([
        [Paragraph(f"<font color='#77869A'>CLIENT</font><br/><b>{client}</b><br/>{email}",styles["normal"]),Paragraph(f"<font color='#77869A'>DATES DU SÉJOUR</font><br/><b>Du {arrival} au {departure}</b><br/>{stay['nights']} nuitée(s) · {stay['rooms']} chambre(s)",styles["normal"])],
        [Paragraph(f"<font color='#77869A'>CATÉGORIE</font><br/><b>{escape(room_labels.get(stay['room_type'], stay['room_type']))}</b>",styles["normal"]),Paragraph(f"<font color='#77869A'>VOYAGEURS</font><br/><b>{escape(guest_label)}</b>",styles["normal"])],
    ],colWidths=[85*mm,85*mm])
    info.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),colors.white),("BOX",(0,0),(-1,-1),.6,LINE),("INNERGRID",(0,0),(-1,-1),.5,LINE),("VALIGN",(0,0),(-1,-1),"TOP"),("LEFTPADDING",(0,0),(-1,-1),9),("RIGHTPADDING",(0,0),(-1,-1),9),("TOPPADDING",(0,0),(-1,-1),8),("BOTTOMPADDING",(0,0),(-1,-1),8)]))
    story.append(info)
    story.append(Paragraph("SYNTHÈSE DU SÉJOUR", styles["section"]))
    average_night_cents=round(stay["room_subtotal_cents"]/stay["nights"])
    stay_room=stay.get("upgrade_room_type") if stay.get("offer_choice")=="UPGRADE" else stay["room_type"]
    offered_label=room_labels.get(stay_room,stay_room)
    stay_detail=f"{stay['nights']} nuitée(s) · {stay['rooms']} chambre(s) · {offered_label} · hébergement moyen de {_money(average_night_cents)} par nuit"
    if stay["discount_cents"]:
        stay_detail += " avant avantage"
    rows = [["PRESTATION","DÉTAIL","MONTANT"],
            ["Hébergement",stay_detail,_money(stay["room_subtotal_cents"])]]
    if stay.get("infants"):
        rows.append(["Lit bébé", "Mise à disposition gratuite", _money(0)])
    detail = Table(rows,colWidths=[32*mm,98*mm,40*mm],repeatRows=1)
    detail.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),NAVY),("TEXTCOLOR",(0,0),(-1,0),colors.white),("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),("FONTSIZE",(0,0),(-1,-1),7.5),("TEXTCOLOR",(0,1),(-1,-1),INK),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,PALE]),("GRID",(0,0),(-1,-1),.35,LINE),("ALIGN",(1,1),(-1,-1),"RIGHT"),("VALIGN",(0,0),(-1,-1),"MIDDLE"),("LEFTPADDING",(0,0),(-1,-1),6),("RIGHTPADDING",(0,0),(-1,-1),6),("TOPPADDING",(0,0),(-1,-1),7),("BOTTOMPADDING",(0,0),(-1,-1),7)]))
    story.append(detail)
    totals = [[Paragraph("Hébergement",styles["normal"]),Paragraph(_money(stay["room_subtotal_cents"]),styles["right"])]]
    if stay.get("offer_choice_required"):
        totals.append([Paragraph("Avantage commercial à arbitrer",styles["normal"]),Paragraph("À choisir",styles["right"])])
    elif stay["discount_cents"]:
        totals.append([Paragraph("Quatrième nuit offerte",styles["normal"]),Paragraph("- " + _money(stay["discount_cents"]),styles["right"])])
    if stay.get("breakfast_per_guest_morning_cents") is not None:
        breakfast_parts=[]
        if stay.get("adults",0): breakfast_parts.append(f"{stay['adults']} adulte(s) × {_money(stay['breakfast_per_guest_morning_cents'])}/matinée")
        if stay.get("children",0): breakfast_parts.append(f"{stay['children']} enfant(s) × {_money(stay.get('breakfast_child_per_guest_morning_cents') or 0)}/matinée")
        breakfast_label="Petit-déjeuner"+(" ("+" + ".join(breakfast_parts)+")" if breakfast_parts else "")
        totals.append([Paragraph(breakfast_label,styles["normal"]),Paragraph(_money(stay["breakfast_cents"]),styles["right"])])
    if stay.get("parking_spaces", 0):
        parking_label=f"Parking sécurisé ({stay['parking_spaces']} place(s) × {stay['nights']} nuit(s) × {_money(stay['parking_cents_per_vehicle_night'])}/nuit)"
        totals.append([Paragraph(escape(parking_label),styles["normal"]),Paragraph(_money(stay["parking_cents"]),styles["right"])])
    if stay["taxes_cents"] is not None:
        tax_nights = stay.get("taxable_nights") or stay["nights"]
        tax_rate = stay.get("tax_per_guest_night_cents")
        tax_label = "Taxe de séjour"
        if tax_rate is not None:
            tax_label += f" ({tax_nights} nuit(s) × {stay.get('taxable_adults', stay.get('adults', 0))} adulte(s) × {_money(tax_rate)}/adulte/nuit; enfants exonérés)"
        totals.append([Paragraph(tax_label,styles["normal"]),Paragraph(_money(stay["taxes_cents"]),styles["right"])])
    total_row=len(totals)
    total_label = "TOTAL INDICATIF · AVANT CHOIX COMMERCIAL" if stay.get("offer_choice_required") else ("TOTAL INDICATIF" if stay["taxes_cents"] is not None else "TOTAL INDICATIF · TAXES À CONFIRMER")
    totals.append([Paragraph(total_label,styles["bold"]),Paragraph(_money(stay["total_cents"] if stay["total_cents"] is not None else stay["total_cents_before_taxes"]),styles["total"])])
    totals_table=Table(totals,colWidths=[118*mm,52*mm])
    totals_table.setStyle(TableStyle([("LINEABOVE",(0,total_row),(-1,total_row),1,BLUE),("TOPPADDING",(0,0),(-1,-1),6),("BOTTOMPADDING",(0,0),(-1,-1),6),("ALIGN",(1,0),(1,-1),"RIGHT")]))
    story.extend([Spacer(1,4*mm),totals_table,Spacer(1,5*mm)])
    if stay.get("offer_choice_required"):
        saving = _money(stay["offer_options"]["FOURTH_NIGHT"]["discount_cents"])
        story.append(Paragraph(f"<b>ARBITRAGE HUMAIN REQUIS</b><br/>Choisir une seule option : quatrième nuit offerte (économie de {saving}) ou demande de surclassement, sous réserve de disponibilité. Ces avantages ne sont pas cumulables. Le total ci-dessus est calculé avant cet arbitrage.",styles["small"]))
        story.append(Spacer(1,4*mm))
    elif stay.get("offer_choice") == "UPGRADE":
        upgrade_label=escape(room_labels.get(stay.get("upgrade_room_type"),stay.get("upgrade_room_type") or "catégorie supérieure"))
        upgrade_view=" La vue sur mer est incluse uniquement si le surclassement en Suite Vue Mer est confirmé." if stay.get("upgrade_room_type")=="SUITE_VUE_MER" else " Une vue mer n’est pas garantie dans les autres catégories."
        story.append(Paragraph(f"<b>SURCLASSEMENT PROPOSÉ</b><br/>Surclassement sans supplément vers la catégorie {upgrade_label}, sous réserve de confirmation par notre équipe.{upgrade_view}",styles["small"]))
        story.append(Spacer(1,4*mm))
    elif stay.get("offer_choice") == "FOURTH_NIGHT":
        story.append(Paragraph("<b>AVANTAGE BASSE SAISON</b><br/>La quatrième nuit est offerte dans cette proposition; l’avantage reste soumis à la confirmation finale de la disponibilité par notre équipe.",styles["small"]))
        story.append(Spacer(1,4*mm))
    tax_notice = "Les taxes applicables seront confirmées par notre équipe; les enfants sont exonérés de taxe de séjour." if stay["taxes_cents"] is None else "La taxe de séjour est calculée pour les adultes; les enfants en sont exonérés."
    view_notice=" La catégorie Suite Vue Mer comprend une vue sur mer garantie." if stay["room_type"]=="SUITE_VUE_MER" else ""
    parking_notice=" Le tarif du parking est inclus dans cette estimation; la disponibilité des places reste à confirmer." if stay.get("parking_spaces",0) else ""
    accessible_notice=" La demande de chambre accessible PMR est prise en compte; son attribution reste à confirmer par l’équipe." if stay.get("accessible_room_requested") else ""
    next_step = (
        "Cette proposition tarifaire ne confirme pas une réservation. Si elle vous convient, répondez à ce message afin que notre équipe vérifie une dernière fois les disponibilités et les conditions du séjour. "
        "Aucune chambre n’est bloquée à ce stade. " + tax_notice + view_notice + parking_notice + accessible_notice
    )
    notice = Table([[
        Paragraph("<b>PROCHAINE ÉTAPE</b><br/>" + escape(next_step), styles["normal"])
    ]], colWidths=[170*mm])
    notice.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),PALE),("BOX",(0,0),(-1,-1),.6,LINE),("LINEBEFORE",(0,0),(0,0),2,TEAL),("LEFTPADDING",(0,0),(-1,-1),10),("RIGHTPADDING",(0,0),(-1,-1),10),("TOPPADDING",(0,0),(-1,-1),10),("BOTTOMPADDING",(0,0),(-1,-1),10)]))
    story.append(notice)
    signature=Table([[Paragraph("Bien cordialement,<br/><b>L’équipe de réception</b><br/><font color='#77869A'>Hôtel Azur · Carnon, Hérault</font>",styles["normal"])]],colWidths=[170*mm])
    signature.setStyle(TableStyle([("LINEBEFORE",(0,0),(0,0),2,BLUE),("LEFTPADDING",(0,0),(-1,-1),10),("TOPPADDING",(0,0),(-1,-1),8),("BOTTOMPADDING",(0,0),(-1,-1),3)]))
    story.extend([Spacer(1,4*mm),signature])

    def page_frame(canvas, document):
        canvas.saveState()
        canvas.setFillColor(BLUE)
        canvas.rect(0,A4[1]-3*mm,A4[0],3*mm,fill=1,stroke=0)
        canvas.setStrokeColor(LINE)
        canvas.line(18*mm,13*mm,A4[0]-18*mm,13*mm)
        canvas.setFont("Helvetica",7)
        canvas.setFillColor(MUTED)
        canvas.drawString(18*mm,8*mm,"HÔTEL AZUR · PROPOSITION DE SÉJOUR")
        canvas.drawRightString(A4[0]-18*mm,8*mm,f"Page {document.page}")
        canvas.restoreState()

    doc.build(story,onFirstPage=page_frame,onLaterPages=page_frame)
    return output.getvalue()


def build_spa_catalog_pdf(items: list[dict], english: bool = False) -> bytes:
    """Create the standard Hôtel Azur spa catalogue for customer replies."""
    output=BytesIO()
    doc=SimpleDocTemplate(output,pagesize=A4,rightMargin=20*mm,leftMargin=20*mm,topMargin=22*mm,bottomMargin=20*mm,title="Hôtel Azur · Spa",author="Hôtel Azur")
    base=getSampleStyleSheet()
    title=ParagraphStyle("SpaTitle",parent=base["Title"],fontName="Helvetica-Bold",fontSize=22,textColor=NAVY,alignment=TA_LEFT,spaceAfter=6)
    normal=ParagraphStyle("SpaNormal",parent=base["Normal"],fontName="Helvetica",fontSize=9,leading=14,textColor=INK)
    small=ParagraphStyle("SpaSmall",parent=base["Normal"],fontName="Helvetica",fontSize=8,leading=12,textColor=MUTED)
    translations={
        "Accès espace bien-être · 2 h · client hôtel":"Wellness area access · 2 hours · hotel guest",
        "Accès espace bien-être · 2 h · client extérieur":"Wellness area access · 2 hours · external guest",
        "Accès espace bien-être · journée · client hôtel":"Wellness area access · full day · hotel guest",
        "Massage relaxant · 30 min":"Relaxing massage · 30 min","Massage relaxant · 60 min":"Relaxing massage · 60 min",
        "Soin du visage · 60 min":"Facial treatment · 60 min","Gommage corporel · 30 min":"Body scrub · 30 min",
        "Escapade détente · accès 2 h + massage 30 min":"Relaxation escape · 2-hour access + 30-min massage",
        "Parenthèse bien-être · accès 2 h + massage 60 min":"Wellness interlude · 2-hour access + 60-min massage",
        "Journée relaxation · accès journée + soin visage":"Relaxation day · full-day access + facial treatment",
    }
    logo_path=Path(__file__).resolve().parent.parent/"web"/"azur-script-mark.png"
    logo=PdfImage(str(logo_path),width=31*mm,height=27.7*mm) if logo_path.is_file() else Paragraph("<b>HÔTEL AZUR</b>",title)
    brand=Table([[logo,Paragraph("<b>HÔTEL AZUR · SPA</b><br/><font size='8' color='#77869A'>CARNON · HÉRAULT</font>",normal)]],colWidths=[38*mm,132*mm])
    brand.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"MIDDLE"),("BOTTOMPADDING",(0,0),(-1,-1),5)]))
    heading="Spa treatments and prices" if english else "Carte des soins et tarifs"
    story=[brand,Paragraph(heading,small),Spacer(1,8*mm)]
    rows=[["SERVICE" if english else "PRESTATION","INDICATIVE PRICE" if english else "TARIF INDICATIF"]]
    for item in items:
        service=str(item.get("service","")).strip()
        name=translations.get(service,service) if english else service
        unit=str(item.get("unit","")).strip()
        if english: unit={"par personne":"per person","par soin":"per treatment"}.get(unit,unit)
        amount=_money(round(float(item["price_eur"])*100))
        rows.append([Paragraph(escape(name),normal),Paragraph(escape(amount+(" / " + unit if unit else "")),normal)])
    table=Table(rows,colWidths=[112*mm,58*mm],repeatRows=1)
    table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),NAVY),("TEXTCOLOR",(0,0),(-1,0),colors.white),("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),("FONTSIZE",(0,0),(-1,0),8),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,PALE]),("GRID",(0,0),(-1,-1),.4,LINE),("VALIGN",(0,0),(-1,-1),"MIDDLE"),("LEFTPADDING",(0,0),(-1,-1),8),("RIGHTPADDING",(0,0),(-1,-1),8),("TOPPADDING",(0,0),(-1,-1),8),("BOTTOMPADDING",(0,0),(-1,-1),8)]))
    policy=("Advance booking is recommended for treatments and massages. Wellness area access is by reservation. Cancellation is free up to 24 hours beforehand; later cancellation is charged at 50% of the billed amount. Minimum age: 16." if english else "Réservation recommandée pour les soins et massages. Accès à l’espace bien-être sur réservation. Annulation gratuite jusqu’à 24 h avant; passé ce délai, 50 % du montant facturé sont dus. Âge minimum : 16 ans.")
    signature=("Kind regards,<br/><b>Hôtel Azur Reception</b><br/>Carnon, Hérault" if english else "Bien cordialement,<br/><b>L’équipe de réception</b><br/>Hôtel Azur · Carnon, Hérault")
    story.extend([table,Spacer(1,8*mm),Paragraph(policy,normal),Spacer(1,12*mm),Paragraph(signature,normal)])
    doc.build(story)
    return output.getvalue()


def build_spring_estimate_pdf(estimate: dict) -> bytes:
    """Build a date-flexible spring-holiday estimate, not a room-availability quote."""
    output=BytesIO()
    doc=SimpleDocTemplate(output,pagesize=A4,rightMargin=18*mm,leftMargin=18*mm,topMargin=18*mm,bottomMargin=18*mm,title="Estimation indicative · Vacances de printemps",author="Hôtel Azur")
    base=getSampleStyleSheet()
    title=ParagraphStyle("SpringTitle",parent=base["Title"],fontName="Helvetica-Bold",fontSize=21,leading=25,textColor=NAVY,alignment=TA_LEFT,spaceAfter=4)
    normal=ParagraphStyle("SpringNormal",parent=base["Normal"],fontName="Helvetica",fontSize=9,leading=13,textColor=INK)
    small=ParagraphStyle("SpringSmall",parent=base["Normal"],fontName="Helvetica",fontSize=7.5,leading=10,textColor=MUTED)
    logo_path=Path(__file__).resolve().parent.parent/"web"/"azur-script-mark.png"
    logo=PdfImage(str(logo_path),width=30*mm,height=27*mm) if logo_path.is_file() else Paragraph("<b>HÔTEL AZUR</b>",title)
    brand=Table([[logo,Paragraph("<b>HÔTEL AZUR</b><br/><font size='8' color='#77869A'>CARNON · HÉRAULT</font>",normal),Paragraph("ESTIMATION INDICATIVE",ParagraphStyle("SpringRight",parent=normal,alignment=TA_RIGHT))]],colWidths=[38*mm,77*mm,55*mm])
    brand.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"MIDDLE"),("BOTTOMPADDING",(0,0),(-1,-1),6)]))
    story=[brand,Spacer(1,5*mm),Paragraph("Séjour pendant les vacances de printemps",title),Paragraph(f"Zone C · période de référence : {escape(estimate['period_label'])}",small),Spacer(1,4*mm)]
    guests=f"{estimate['adults']} adulte(s) · {estimate['children']} enfant(s)"
    story.append(Paragraph(f"<b>Voyageurs :</b> {guests}<br/><b>Durées comparées :</b> 3 ou 4 nuitées<br/><b>Saison appliquée :</b> haute saison",normal))
    story.append(Spacer(1,4*mm))
    rows=[["OPTION D’HÉBERGEMENT","3 NUITÉES","4 NUITÉES"]]
    for option in estimate["options"]:
        rows.append([Paragraph(f"<b>{escape(option['label'])}</b><br/>{option['rooms']} chambres · {option['capacity']} pers. max./chambre",normal),Paragraph(f"Hébergement { _money(option['room_3'])}<br/>Taxe { _money(option['tax_3'])}<br/><b>Total { _money(option['total_3'])}</b>",normal),Paragraph(f"Hébergement { _money(option['room_4'])}<br/>Taxe { _money(option['tax_4'])}<br/><b>Total { _money(option['total_4'])}</b>",normal)])
    table=Table(rows,colWidths=[63*mm,53.5*mm,53.5*mm],repeatRows=1)
    table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),NAVY),("TEXTCOLOR",(0,0),(-1,0),colors.white),("FONTNAME",(0,0),(-1,0),"Helvetica-Bold"),("FONTSIZE",(0,0),(-1,-1),8),("VALIGN",(0,0),(-1,-1),"TOP"),("GRID",(0,0),(-1,-1),.4,LINE),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,PALE]),("LEFTPADDING",(0,0),(-1,-1),7),("RIGHTPADDING",(0,0),(-1,-1),7),("TOPPADDING",(0,0),(-1,-1),8),("BOTTOMPADDING",(0,0),(-1,-1),8)]))
    story.extend([table,Spacer(1,5*mm)])
    story.append(Paragraph(f"Petit-déjeuner en option : {_money(estimate['breakfast_3'])} pour 3 matinées ou {_money(estimate['breakfast_4'])} pour 4 matinées, pour l’ensemble des voyageurs.",normal))
    story.append(Spacer(1,4*mm))
    notes=("Les chambres Standard et Supérieure accueillent jusqu’à 2 personnes chacune; deux chambres sont donc prévues pour 3 voyageurs. Une Suite Vue Mer accueille jusqu’à 4 personnes dans une seule chambre. La taxe de séjour est incluse au total (enfants exonérés). Les vacances scolaires de printemps étant en haute saison, l’offre « quatrième nuit offerte » de basse saison ne s’applique pas. Aucune disponibilité n’est vérifiée ni bloquée dans cette estimation. Les montants seront recalculés aux dates exactes et le devis définitif dépendra des disponibilités." if estimate["children"] else "La taxe de séjour est incluse au total. Les vacances scolaires de printemps étant en haute saison, l’offre « quatrième nuit offerte » de basse saison ne s’applique pas. Aucune disponibilité n’est vérifiée ni bloquée dans cette estimation. Les montants seront recalculés aux dates exactes et le devis définitif dépendra des disponibilités.")
    story.append(Paragraph(escape(notes),small))
    story.extend([Spacer(1,7*mm),Paragraph("Bien cordialement,<br/><b>L’équipe de réception de l’Hôtel Azur</b><br/>Carnon · Hérault",normal)])
    doc.build(story)
    return output.getvalue()


def build_restaurant_menu_pdf(price_bands: list[dict], english: bool = False, location: str = "Carnon · Hérault") -> bytes:
    """Create a Mediterranean à la carte menu priced within configured ranges."""
    output=BytesIO()
    doc=SimpleDocTemplate(output,pagesize=A4,rightMargin=20*mm,leftMargin=20*mm,topMargin=18*mm,bottomMargin=18*mm,title="Hôtel Azur · Restaurant",author="Hôtel Azur")
    base=getSampleStyleSheet()
    title=ParagraphStyle("MenuTitle",parent=base["Title"],fontName="Helvetica-Bold",fontSize=21,textColor=NAVY,alignment=TA_LEFT,spaceAfter=4)
    normal=ParagraphStyle("MenuNormal",parent=base["Normal"],fontName="Helvetica",fontSize=9,leading=13,textColor=INK)
    small=ParagraphStyle("MenuSmall",parent=base["Normal"],fontName="Helvetica",fontSize=8,leading=12,textColor=MUTED)
    bands={str(item.get("service","")).casefold():item for item in price_bands if isinstance(item,dict)}
    # Ratios distribute the dishes across the user-approved price bands.
    dishes=[
        ("Entrées","Starters",[("Tomates anciennes, stracciatella et basilic", "Heirloom tomatoes, stracciatella and basil",.20),("Houmous maison, légumes croquants et pita grillé","House hummus, crisp vegetables and toasted pita",.35),("Tartare de daurade, citron et herbes fraîches","Sea bream tartare, lemon and fresh herbs",.70),("Poulpe grillé, pommes de terre fondantes et paprika fumé","Grilled octopus, tender potatoes and smoked paprika",.88)]),
        ("Plats","Main courses",[("Daurade rôtie, fenouil braisé et sauce vierge","Roasted sea bream, braised fennel and sauce vierge",27),("Linguine aux palourdes, ail, persil et citron","Linguine with clams, garlic, parsley and lemon",24),("Suprême de volaille fermière, légumes du soleil et jus au thym","Farm chicken supreme, Provençal vegetables and thyme jus",22),("Pavé de thon mi-cuit, ratatouille et olives","Seared tuna, ratatouille and olives",32)]),
        ("Desserts","Desserts",[("Panna cotta à la fleur d’oranger et agrumes confits","Orange-blossom panna cotta and candied citrus",.20),("Tarte fine aux abricots, romarin et glace vanille","Apricot tart, rosemary and vanilla ice cream",.40),("Tiramisu au café et à la cardamome","Coffee and cardamom tiramisu",.68),("Mousse au chocolat noir, huile d’olive et fleur de sel","Dark chocolate mousse, olive oil and fleur de sel",.88)])]
    logo_path=Path(__file__).resolve().parent.parent/"web"/"azur-script-mark.png"
    logo=PdfImage(str(logo_path),width=31*mm,height=27.7*mm) if logo_path.is_file() else Paragraph("<b>HÔTEL AZUR</b>",title)
    brand=Table([[logo,Paragraph("<b>HÔTEL AZUR · RESTAURANT</b><br/><font size='8' color='#77869A'>"+escape(location)+"</font>",normal)]],colWidths=[38*mm,132*mm])
    brand.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"MIDDLE"),("BOTTOMPADDING",(0,0),(-1,-1),5)]))
    story=[brand,Paragraph("Carte méditerranéenne · Cuisine à la carte" if not english else "Mediterranean menu · À la carte",title),Paragraph("Une cuisine inspirée du littoral et des produits de saison." if not english else "Coastal flavours inspired by seasonal ingredients.",small),Spacer(1,5*mm)]
    # `dishes` stores the French category first and the English category second.
    # Keep that order here so settings keys match the French service names.
    for category_fr,category_en,items in dishes:
        label=category_en if english else category_fr
        story.append(Paragraph(label.upper(),ParagraphStyle("MenuSection"+label,parent=normal,fontName="Helvetica-Bold",fontSize=11,textColor=TEAL,spaceBefore=3,spaceAfter=3)))
        rows=[]
        band=bands.get(category_fr.casefold(),{})
        low=float(band.get("price_min_eur",12 if category_fr=="Entrées" else 22 if category_fr=="Plats" else 9))
        high=float(band.get("price_max_eur",18 if category_fr=="Entrées" else 32 if category_fr=="Plats" else 12))
        for item_index,(fr,en,price_or_ratio) in enumerate(items):
            if category_fr=="Plats":
                price=max(round(low),min(round(high),int(price_or_ratio)))
            else:
                price=round(low+(high-low)*float(price_or_ratio))
            name=en if english else fr
            rows.append([Paragraph(escape(name),normal),Paragraph(_money(price*100),normal)])
        table=Table(rows,colWidths=[142*mm,28*mm])
        table.setStyle(TableStyle([("LINEBELOW",(0,0),(-1,-1),.35,LINE),("VALIGN",(0,0),(-1,-1),"MIDDLE"),("ALIGN",(1,0),(1,-1),"RIGHT"),("LEFTPADDING",(0,0),(-1,-1),4),("RIGHTPADDING",(0,0),(-1,-1),4),("TOPPADDING",(0,0),(-1,-1),5),("BOTTOMPADDING",(0,0),(-1,-1),5)]))
        story.extend([table,Spacer(1,3*mm)])
    foot=("Restaurant menu à la carte; no fixed lunch/dinner set menu or children’s menu. Please tell us about any allergy so our team can check with the kitchen." if english else "Restaurant à la carte, sans formule déjeuner ou dîner ni menu enfant. Merci de signaler toute allergie afin que notre équipe vérifie les possibilités auprès de la cuisine.")
    story.extend([Spacer(1,3*mm),Paragraph(foot,small),Spacer(1,7*mm),Paragraph(("Kind regards,<br/><b>Hôtel Azur Reception</b><br/>" if english else "Bien cordialement,<br/><b>L’équipe de réception de l’Hôtel Azur</b><br/>")+escape(location),normal)])
    doc.build(story)
    return output.getvalue()
