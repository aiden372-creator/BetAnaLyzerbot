import os
"""
╔══════════════════════════════════════════════════════╗
║           BetAnalyzer Pro — Bot Telegram             ║
║     Picks automatiques 1h avant chaque match         ║
╚══════════════════════════════════════════════════════╝

INSTALLATION:
  pip install python-telegram-bot anthropic pytz aiohttp

DERNIÈRE ÉTAPE:
  Inscris-toi sur the-odds-api.com (gratuit)
  et remplace ODDS_API_KEY avec ta clé
"""

import asyncio
import logging
from datetime import datetime, timedelta

import aiohttp
import pytz
import anthropic

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
)

# ─────────────────────────────────────────────
#  ⚙️  CONFIGURATION
# ─────────────────────────────────────────────

TELEGRAM_TOKEN    = os.environ.get("TELEGRAM_TOKEN")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY")
BANKROLL          = 75.0
TIMEZONE          = "America/Toronto"

# ⚠️ INSCRIS-TOI SUR the-odds-api.com (gratuit) et mets ta clé ici
ODDS_API_KEY      = os.environ.get("ODDS_API_KEY")

SPORTS = [
    "soccer_france_ligue_one",
    "soccer_england_league1",
    "soccer_spain_la_liga",
    "basketball_nba",
    "icehockey_nhl",
    "mma_mixed_martial_arts",
    "americanfootball_nfl",
    "tennis_atp_french_open",
]

# ─────────────────────────────────────────────

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

subscribers: set = set()
scheduled_matches: dict = {}


# ─────────────────────────────────────────────
#  RÉCUPÉRATION DES MATCHS
# ─────────────────────────────────────────────

async def get_matchs_du_jour() -> list:
    matchs = []
    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    demain = now + timedelta(days=1)

    async with aiohttp.ClientSession() as session:
        for sport in SPORTS:
            try:
                url = (
                    f"https://api.the-odds-api.com/v4/sports/{sport}/odds"
                    f"?apiKey={ODDS_API_KEY}&regions=eu&markets=h2h&oddsFormat=decimal"
                )
                async with session.get(url) as resp:
                    if resp.status != 200:
                        continue
                    data = await resp.json()

                    for match in data:
                        commence_time = datetime.fromisoformat(
                            match["commence_time"].replace("Z", "+00:00")
                        ).astimezone(tz)

                        if now < commence_time < demain:
                            best_odds = {}
                            for bookmaker in match.get("bookmakers", [])[:3]:
                                for market in bookmaker.get("markets", []):
                                    if market["key"] == "h2h":
                                        for outcome in market["outcomes"]:
                                            name = outcome["name"]
                                            price = outcome["price"]
                                            if name not in best_odds or price > best_odds[name]["cote"]:
                                                best_odds[name] = {
                                                    "cote": price,
                                                    "bookmaker": bookmaker["title"],
                                                }

                            matchs.append({
                                "id": match["id"],
                                "sport": sport,
                                "domicile": match["home_team"],
                                "exterieur": match["away_team"],
                                "heure": commence_time,
                                "cotes": best_odds,
                            })
            except Exception as e:
                logger.error(f"Erreur {sport}: {e}")

    matchs.sort(key=lambda x: x["heure"])
    logger.info(f"{len(matchs)} matchs trouvés")
    return matchs


# ─────────────────────────────────────────────
#  GÉNÉRATION DU PICK (Claude AI + Web Search)
# ─────────────────────────────────────────────

async def generer_pick(match: dict) -> str:
    heure_str = match["heure"].strftime("%H:%M")
    sport_clean = match["sport"].replace("_", " ").title()

    cotes_str = ""
    for equipe, info in match["cotes"].items():
        cotes_str += f"  • {equipe}: {info['cote']} ({info['bookmaker']})\n"

    try:
        response = client.messages.create(
            model="claude-sonnet-4-20250514",
            max_tokens=700,
            system=(
                "Tu es BetAnalyzer Pro, expert en paris sportifs. "
                "Probabilités RÉALISTES uniquement (55-72% max). "
                "Réponds en français. Sois concis et précis."
            ),
            tools=[{"type": "web_search_20250305", "name": "web_search"}],
            messages=[{
                "role": "user",
                "content": (
                    f"Analyse ce match et génère UN seul pick de haute valeur.\n\n"
                    f"Match: {match['domicile']} vs {match['exterieur']}\n"
                    f"Sport: {sport_clean}\n"
                    f"Heure: {heure_str} (Toronto)\n"
                    f"Cotes:\n{cotes_str}\n"
                    f"Bankroll: {BANKROLL}$ CAD\n\n"
                    f"Recherche: forme récente, blessures, head-to-head.\n\n"
                    f"Format de réponse OBLIGATOIRE:\n\n"
                    f"⚡ *PICK — {heure_str}*\n"
                    f"🏆 {sport_clean}\n"
                    f"⚔️ {match['domicile']} vs {match['exterieur']}\n\n"
                    f"✅ *Paris:* [ton pick]\n"
                    f"📊 *Cote:* [X.XX] chez [Bookmaker]\n"
                    f"🎯 *Probabilité:* [XX]%\n"
                    f"💡 *Analyse:* [3-4 phrases]\n"
                    f"💰 *Mise Kelly suggérée:* [X.XX]$ CAD _(tu choisis ta mise)_\n\n"
                    f"⚠️ _Joue responsablement. 19+ au Canada._"
                ),
            }],
        )

        texte = "".join(b.text for b in response.content if hasattr(b, "text"))
        return texte if texte else "❌ Analyse indisponible pour ce match."

    except Exception as e:
        logger.error(f"Erreur Claude: {e}")
        return f"❌ Erreur d'analyse: {str(e)}"


# ─────────────────────────────────────────────
#  PLANIFICATION AUTOMATIQUE
# ─────────────────────────────────────────────

async def planifier_picks(app: Application) -> None:
    if not subscribers:
        return

    matchs = await get_matchs_du_jour()
    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    nouveaux = 0

    for match in matchs:
        mid = match["id"]
        if mid in scheduled_matches:
            continue

        heure_envoi = match["heure"] - timedelta(hours=1)
        if heure_envoi <= now:
            continue

        delai = (heure_envoi - now).total_seconds()

        for chat_id in subscribers.copy():
            app.job_queue.run_once(
                callback=envoyer_pick,
                when=delai,
                chat_id=chat_id,
                name=f"match_{mid}_{chat_id}",
                data=match,
            )

        scheduled_matches[mid] = True
        nouveaux += 1
        logger.info(
            f"Pick planifié: {match['domicile']} vs {match['exterieur']} "
            f"à {heure_envoi.strftime('%H:%M')}"
        )

    logger.info(f"{nouveaux} nouveaux picks planifiés")


async def envoyer_pick(context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = context.job.chat_id
    match = context.job.data
    heure_str = match["heure"].strftime("%H:%M")

    msg = await context.bot.send_message(
        chat_id=chat_id,
        text=(
            f"⏳ *Analyse en cours...*\n"
            f"🔍 {match['domicile']} vs {match['exterieur']}\n"
            f"⏰ Match dans 1h ({heure_str}) — pick en cours !"
        ),
        parse_mode="Markdown",
    )

    pick = await generer_pick(match)

    keyboard = [[
        InlineKeyboardButton("✅ Pris !", callback_data="pris"),
        InlineKeyboardButton("🔄 Réanalyser", callback_data=f"reanalyze"),
    ]]

    await msg.edit_text(
        pick,
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


async def job_verification_horaire(context: ContextTypes.DEFAULT_TYPE) -> None:
    await planifier_picks(context.application)


# ─────────────────────────────────────────────
#  COMMANDES
# ─────────────────────────────────────────────

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    subscribers.add(chat_id)

    jobs = context.job_queue.get_jobs_by_name(f"check_{chat_id}")
    if not jobs:
        context.job_queue.run_repeating(
            job_verification_horaire,
            interval=3600,
            first=10,
            name=f"check_{chat_id}",
            chat_id=chat_id,
        )

    await update.message.reply_text(
        "⏳ *Activation en cours...*\nJe cherche les matchs du jour !",
        parse_mode="Markdown",
    )

    matchs = await get_matchs_du_jour()
    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)

    liste = ""
    for m in matchs[:10]:
        heure_envoi = m["heure"] - timedelta(hours=1)
        if heure_envoi > now:
            liste += (
                f"• {m['domicile']} vs {m['exterieur']} "
                f"— pick à {heure_envoi.strftime('%H:%M')}\n"
            )

    msg = (
        f"✅ *BetAnalyzer Pro activé !*\n\n"
        + (f"📅 *Picks planifiés aujourd'hui:*\n{liste}\n" if liste else "Aucun match à venir ce soir.\n\n")
        + f"💡 Pick envoyé *1h avant chaque match*\n\n"
        f"📋 *Commandes:*\n"
        f"/matchs — Voir les matchs du jour\n"
        f"/picks — Pick du prochain match maintenant\n"
        f"/bankroll — Gestion bankroll\n"
        f"/stop — Désactiver\n\n"
        f"⚠️ _Joue responsablement. 19+ au Canada._"
    )

    await update.message.reply_text(msg, parse_mode="Markdown")
    await planifier_picks(context.application)


async def cmd_matchs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text("⏳ *Chargement des matchs...*", parse_mode="Markdown")

    matchs = await get_matchs_du_jour()
    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)

    if not matchs:
        await update.message.reply_text("😔 Aucun match trouvé aujourd'hui.")
        return

    texte = "📅 *MATCHS DU JOUR*\n\n"
    sport_actuel = ""

    for m in matchs:
        sport_clean = m["sport"].replace("_", " ").title()
        if sport_clean != sport_actuel:
            texte += f"\n🏆 *{sport_clean}*\n"
            sport_actuel = sport_clean

        heure_match = m["heure"].strftime("%H:%M")
        heure_pick = (m["heure"] - timedelta(hours=1)).strftime("%H:%M")
        statut = "✅" if (m["heure"] - timedelta(hours=1)) > now else "⏰"

        texte += (
            f"{statut} {m['domicile']} vs {m['exterieur']}\n"
            f"   🕐 Match: {heure_match} · Pick: {heure_pick}\n"
        )

    await update.message.reply_text(texte[:4000], parse_mode="Markdown")


async def cmd_picks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text("⏳ *Recherche du prochain match...*", parse_mode="Markdown")

    matchs = await get_matchs_du_jour()
    tz = pytz.timezone(TIMEZONE)
    now = datetime.now(tz)
    prochains = [m for m in matchs if m["heure"] > now]

    if not prochains:
        await update.message.reply_text("😔 Aucun match à venir aujourd'hui.")
        return

    match = prochains[0]
    msg = await update.message.reply_text(
        f"⏳ *Analyse: {match['domicile']} vs {match['exterieur']}*",
        parse_mode="Markdown",
    )

    pick = await generer_pick(match)

    keyboard = [[
        InlineKeyboardButton("✅ Pris !", callback_data="pris"),
        InlineKeyboardButton("⏭ Prochain", callback_data="prochain"),
    ]]

    await msg.edit_text(pick, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(keyboard))


async def cmd_bankroll(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = (
        f"💰 *Gestion Bankroll*\n\n"
        f"📊 Bankroll: *{BANKROLL}$ CAD*\n\n"
        f"📐 *Mises recommandées:*\n"
        f"├ 🟢 Prudent (2%): {BANKROLL * 0.02:.2f}$\n"
        f"├ 🟡 Modéré (5%): {BANKROLL * 0.05:.2f}$\n"
        f"└ 🔴 Agressif (8%): {BANKROLL * 0.08:.2f}$\n\n"
        f"⚠️ _Tu choisis toujours ta mise toi-même._"
    )
    await update.message.reply_text(msg, parse_mode="Markdown")


async def cmd_stop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    subscribers.discard(chat_id)

    for job in context.job_queue.get_jobs_by_name(f"check_{chat_id}"):
        job.schedule_removal()

    await update.message.reply_text(
        "⛔ Picks désactivés. Tape /start pour réactiver.",
        parse_mode="Markdown",
    )


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()

    if query.data == "pris":
        await query.answer("✅ Bon courage ! Joue responsablement. 🍀", show_alert=True)

    elif query.data == "prochain":
        matchs = await get_matchs_du_jour()
        tz = pytz.timezone(TIMEZONE)
        now = datetime.now(tz)
        prochains = [m for m in matchs if m["heure"] > now]

        if len(prochains) > 1:
            pick = await generer_pick(prochains[1])
            keyboard = [[
                InlineKeyboardButton("✅ Pris !", callback_data="pris"),
                InlineKeyboardButton("⏭ Prochain", callback_data="prochain"),
            ]]
            await query.edit_message_text(
                pick, parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
        else:
            await query.answer("Plus de matchs aujourd'hui !", show_alert=True)


# ─────────────────────────────────────────────
#  MAIN
# ─────────────────────────────────────────────

def main() -> None:
    app = Application.builder().token(TELEGRAM_TOKEN).build()

    app.add_handler(CommandHandler("start",    cmd_start))
    app.add_handler(CommandHandler("matchs",   cmd_matchs))
    app.add_handler(CommandHandler("picks",    cmd_picks))
    app.add_handler(CommandHandler("bankroll", cmd_bankroll))
    app.add_handler(CommandHandler("stop",     cmd_stop))
    app.add_handler(CallbackQueryHandler(callback_handler))

    logger.info("🚀 BetAnalyzer Pro — Picks 1h avant chaque match !")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
