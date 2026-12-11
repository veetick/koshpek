from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.error import BadRequest, Forbidden
from copy import deepcopy
import copy
import asyncio
import random
import json
import os
import io
from datetime import datetime

from dotenv import load_dotenv
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMINS = os.getenv("ADMINS")
MANDATORY_CHANNEL = os.getenv("MANDATORY_CHANNEL")
DB_PATH = os.getenv("DB_PATH")  


ROCK = "🪨"
WOOD = "🪵"
EMPTY = "ㅤ"

games = {}
singleplayer_sessions = {}


# database
def load_db():
    if not os.path.exists(DB_PATH):
        return {"users": {}, "config": {"mandatory_channel": MANDATORY_CHANNEL}}
    try:
        with open(DB_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            data.setdefault("users", {})
            data.setdefault("config", {})
            data["config"].setdefault("mandatory_channel", MANDATORY_CHANNEL)
            return data
    except Exception:
        return {"users": {}, "config": {"mandatory_channel": MANDATORY_CHANNEL}}

def save_db(db):
    tmp = DB_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DB_PATH)

db = load_db()

# db mandat channel
MANDATORY_CHANNEL = db.get("config", {}).get("mandatory_channel", MANDATORY_CHANNEL) or ""

def _ensure_user_fields(uid_str: str):
    u = db.setdefault("users", {}).setdefault(uid_str, {})
    u.setdefault("wins", 0)
    u.setdefault("losses", 0)
    u.setdefault("score", u.get("wins", 0) - u.get("losses", 0))
    u.setdefault("updated_at", datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"))

def upsert_user(user_obj, is_subscribed=None):
    uid = str(user_obj.id)
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    users = db.setdefault("users", {})

    existing = users.get(uid, {})
    existing["id"] = user_obj.id
    existing["username"] = user_obj.username
    existing["first_name"] = user_obj.first_name
    existing["last_name"] = user_obj.last_name
    existing.setdefault("joined_at", now)
    if is_subscribed is not None:
        existing["is_subscribed"] = bool(is_subscribed)
    else:
        existing.setdefault("is_subscribed", False)
    existing.setdefault("wins", 0)
    existing.setdefault("losses", 0)
    existing.setdefault("score", existing["wins"] - existing["losses"])
    existing.setdefault("updated_at", now)

    users[uid] = existing
    save_db(db)

# db helpers
def get_total_users():
    return len(db.get("users", {}))

def get_all_user_ids():
    return [u["id"] for u in db.get("users", {}).values()]

def update_multiplayer_result(winner_id: int, loser_id: int):
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    winner_key = str(winner_id)
    loser_key = str(loser_id)

    _ensure_user_fields(winner_key)
    _ensure_user_fields(loser_key)

    win_u = db["users"][winner_key]
    lose_u = db["users"][loser_key]

    win_u["wins"] = win_u.get("wins", 0) + 1
    lose_u["losses"] = lose_u.get("losses", 0) + 1

    win_u["score"] = win_u["wins"] - win_u["losses"] + 1
    lose_u["score"] = lose_u["wins"] - lose_u["losses"] - 1

    win_u["updated_at"] = now
    lose_u["updated_at"] = now

    save_db(db)

def update_singleplayer_result(user_id: int, player_won: bool):
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    key = str(user_id)
    _ensure_user_fields(key)
    u = db["users"][key]

    if player_won:
        u["wins"] = u.get("wins", 0) + 1
    else:
        u["losses"] = u.get("losses", 0) + 1

    u["score"] = u["wins"] - u["losses"]
    u["updated_at"] = now
    save_db(db)



# mandat sub check
async def check_subscription(context: ContextTypes.DEFAULT_TYPE, user_id: int):
    if not MANDATORY_CHANNEL:
        upsert_user(await context.bot.get_chat(user_id), is_subscribed=True)
        return True

    try:
        member = await context.bot.get_chat_member(MANDATORY_CHANNEL, user_id)
        status = member.status  # e.g. "member", "creator", "administrator", "left", "kicked"
        is_sub = status not in ("left", "kicked")
        upsert_user(await context.bot.get_chat(user_id), is_subscribed=is_sub)
        return is_sub
    except Exception:
        upsert_user(await context.bot.get_chat(user_id), is_subscribed=False)
        return False


async def ensure_user_registered_and_subscribed(update_or_query, context: ContextTypes.DEFAULT_TYPE):
    user = None
    if hasattr(update_or_query, "from_user") and update_or_query.from_user:
        user = update_or_query.from_user
    elif hasattr(update_or_query, "effective_user") and update_or_query.effective_user:
        user = update_or_query.effective_user
    else:
        return None, False

    upsert_user(user, is_subscribed=db.get("users", {}).get(str(user.id), {}).get("is_subscribed", False))

    is_sub = await check_subscription(context, user.id)
    return user, is_sub


# game funcs
def starting_board():
    return [
        [WOOD, WOOD, WOOD],
        [EMPTY, EMPTY, EMPTY],
        [ROCK, ROCK, ROCK],
    ]

def board_for_player(board, player_piece):
    if player_piece == ROCK:
        return board
    else:
        return board[::-1]

def map_coords_for_player(r, c, player_piece):
    if player_piece == ROCK:
        return r, c
    else:
        return 2 - r, c

def render_board(board_view):
    keyboard = []
    for r, row in enumerate(board_view):
        row_buttons = []
        for c, cell in enumerate(row):
            row_buttons.append(InlineKeyboardButton(text=cell, callback_data=f"{r}{c}"))
        keyboard.append(row_buttons)
    return keyboard

def get_available_moves(board, player):
    moves = []
    directions = [(-1, 0), (1, 0), (0, -1), (0, 1),
                  (-1, -1), (-1, 1), (1, -1), (1, 1)]
    for r in range(3):
        for c in range(3):
            if board[r][c] == player:
                for dr, dc in directions:
                    nr, nc = r + dr, c + dc
                    if 0 <= nr < 3 and 0 <= nc < 3 and board[nr][nc] == EMPTY:
                        moves.append(((r, c), (nr, nc)))
    return moves

def move(board, from_pos, to_pos, player):
    fr, fc = from_pos
    tr, tc = to_pos
    if board[fr][fc] != player:
        raise ValueError(f"Illegal move: {from_pos} is not {player}")
    if board[tr][tc] != EMPTY:
        raise ValueError(f"Illegal move: {to_pos} is not empty")
    if abs(fr - tr) > 1 or abs(fc - tc) > 1:
        raise ValueError(f"Illegal move: too far {from_pos}->{to_pos}")

    board[tr][tc] = player
    board[fr][fc] = EMPTY


    return board

def checkwin(board, player):
    winlines = [
        {(0,0), (0,1), (0,2)},
        {(1,0), (1,1), (1,2)},
        {(2,0), (2,1), (2,2)},
        {(0,0), (1,0), (2,0)},
        {(0,1), (1,1), (2,1)},
        {(0,2), (1,2), (2,2)},
        {(0,0), (1,1), (2,2)},
        {(0,2), (1,1), (2,0)},
    ]

    positions = {(r, c) for r in range(3) for c in range(3) if board[r][c] == player}

    initial_line_rock = {(2,0),(2,1),(2,2)}
    initial_line_wood = {(0,0),(0,1),(0,2)}

    for line in winlines:
        if line <= positions:
            if player == ROCK and line == initial_line_rock:
                continue
            if player == WOOD and line == initial_line_wood:
                continue
            return True
    return False


#computer move (medium smart)
def computer_move(board, player, opponent):
    moves = get_available_moves(board, player)
    if not moves:
        return None



    # random 1st move
    if board == starting_board():
        return random.choice(moves)

    # random move(1/10 chance)
    if random.random() < 0.1:
        return random.choice(moves)
    #smart moves(9/10 chance)
    safe_moves = []
    for my_from, my_to in moves:
        new_board = deepcopy(board)
        move(new_board, my_from, my_to, player)

        if checkwin(new_board, player):
            return (my_from, my_to)

        opponent_can_win = False
        for ofrom, oto in get_available_moves(new_board, opponent):
            test_board = deepcopy(new_board)
            move(test_board, ofrom, oto, opponent)
            if checkwin(test_board, opponent):
                opponent_can_win = True
                break

        if not opponent_can_win:
            safe_moves.append((my_from, my_to))

    for my_from, my_to in safe_moves:
        new_board = deepcopy(board)
        move(new_board, my_from, my_to, player)
        for ofrom, oto in get_available_moves(board, opponent):
            test_board = deepcopy(board)
            move(test_board, ofrom, oto, opponent)
            if checkwin(test_board, opponent):
                return (my_from, my_to)

    for my_from, my_to in safe_moves:
        if my_to == (1, 1):
            return (my_from, my_to)

    if safe_moves:
        return random.choice(safe_moves)


    return random.choice(moves)

# start and button handlers
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    target = update.message if update.message else update.callback_query
    user, is_sub = await ensure_user_registered_and_subscribed(target, context)

    if not is_sub:
        user_obj = update.effective_user
        channel_label = MANDATORY_CHANNEL if MANDATORY_CHANNEL else "@<no_mandatory_channel_set>"
        keyboard = []
        if MANDATORY_CHANNEL:
            keyboard = [
                [InlineKeyboardButton("🔗 Kanalga qosiliw", url=f"https://t.me/{MANDATORY_CHANNEL.lstrip('@')}")],
                [InlineKeyboardButton("✅ Qosildim", callback_data="check_sub_now")],
            ]
        text = (
            f"👋 Salem, {user_obj.first_name}!\nKoshpek oyini botina xosh keldiniz!\n\n"
            f"Iltimas bottan paydalaniw ushin, botimiz janaliqlari kanalina agza bolin: {channel_label}.\n"
        )
        if update.message:
            await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard) if keyboard else None)
        else:
            await update.callback_query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard) if keyboard else None)
        return
    await send_main_menu(update, context)

async def send_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [
        [InlineKeyboardButton("🤖 Botqa qarsi oynaw", callback_data="mode_single")],
        [InlineKeyboardButton("🙋 Dostim menen oynaw", callback_data="mode_multi")],
        [
            InlineKeyboardButton("👤 Menin profilim", callback_data="myprofile"),
            InlineKeyboardButton("🔝 TOP Oyinshilar", callback_data="top10")
        ],
        [InlineKeyboardButton("ℹ️ Magliwmatlar/Jardem", callback_data="info")],
    ]
    text = "Tomendegi buyriqlardan paydalanin:"

    if update.message:
        await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
    elif update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard))


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user, is_sub = await ensure_user_registered_and_subscribed(query, context)
    data = query.data
    
    if data == "check_sub_now":
        check = await check_subscription(context, user.id)
        if check:
            try:
                await query.delete_message()
            except BadRequest:
                pass
            except Exception:
                pass

            confirmation_msg = await context.bot.send_message(
                chat_id=user.id,
                text="✅ Tekserildi!"
            )

            keyboard = [
                [InlineKeyboardButton("🤖 Botqa qarsi oynaw", callback_data="mode_single")],
                [InlineKeyboardButton("🙋 Dostim menen oynaw", callback_data="mode_multi")],
                [
                    InlineKeyboardButton("👤 Menin profilim", callback_data="myprofile"),
                    InlineKeyboardButton("🔝 TOP Oyinshilar", callback_data="top10")
                ],
                [InlineKeyboardButton("ℹ️ Magliwmatlar/Jardem", callback_data="info")],
            ]
            await asyncio.sleep(1)
            await confirmation_msg.edit_text(
                "Tomendegi buyriqlardan paydalanin:",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
            await context.bot.send_message(
                chat_id=5514511954,
                text=(
                    f"👤Botqa jana oyinshi qosildi:\n\n"
                    f"🆔ID: {update.effective_user.id}\n"
                    f"First Name: {update.effective_user.first_name}"
                )
            )
        else:
            keyboard = []
            if MANDATORY_CHANNEL:
                keyboard = [
                    [InlineKeyboardButton("🔗 Kanalga qosiliw", url=f"https://t.me/{MANDATORY_CHANNEL.lstrip('@')}")],
                    [InlineKeyboardButton("✅ Qosildim", callback_data="check_sub_now")],
                ]
            try:
                await query.edit_message_text(
                    "❌ Siz kanalga qosilmagansiz. Iltimas daslep kanalga qosilin, keyin tekserin.",
                    reply_markup=InlineKeyboardMarkup(keyboard) if keyboard else None
                )
            except BadRequest as e:
                if "Message is not modified" in str(e):
                    pass
        return


    if not is_sub:
        msg = "Bottan paydalaniw ushin botimiz kanalina qosilin:"
        if MANDATORY_CHANNEL:
            msg += f": {MANDATORY_CHANNEL} ham qayta /start basin."
        else:
            msg += ".\n/start basin."
        await query.edit_message_text(msg)
        return

    
    if data == "mode_single":
        keyboard = [
            [InlineKeyboardButton("🪨 Tas", callback_data="single_rock"),
             InlineKeyboardButton("🪵 Shop", callback_data="single_wood")],
            [InlineKeyboardButton("🔙 Artqa", callback_data="back_to_start")],
        ]
        await query.edit_message_text("Tasinizdi saylan:\nEsletpe: juristi taslar(🪨) birinshi baslaydi!", reply_markup=InlineKeyboardMarkup(keyboard))
        return

    if data == "myprofile":
        u = db["users"][str(user.id)]
        name = (u.get("first_name") or "") + (f" {u.get('last_name')}" if u.get("last_name") else "")
        wins = u.get("wins", 0)
        losses = u.get("losses", 0)
        score = u.get("score", wins - losses)

        text = (
            f"👤 Oyinshi ati: {name or '-'}\n"
            f"🆔 ID: {u.get('id', '-')}\n\n"
            f"🌟 Ochko: {score} \n"
            f"🎮 Oyinlar sani: {wins+losses}\n"
            f"🏆 Jenisler: {wins}\n"
            f"☹️ Jenilisler: {losses}"
        )
        await query.edit_message_text(
            text,
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🔙 Artqa", callback_data="back_to_start")]]
            )
        )
    if data == "top10":
        await scoreboard_command(update, context)
        return


    if data == "info":
        link_buttons = []
        link_buttons.append([InlineKeyboardButton("💬 Usinis/Pikir jollaw", url="https://t.me/veetick")])
        link_buttons.append([InlineKeyboardButton("🔙 Artqa", callback_data="back_to_start")])
        await query.edit_message_text(
            "Ko'shpek oyini (sho'p-tas) — qaraqalpaq milliy ham tariyxiy oyinlarinan biri bolip esaplanadi. \n\n"
            "Oyin qagiydalari:\n"
            "• Oyin 2 oyinshi arqali oynaladi.\n"
            "• Harbir oyinshi oz nawbetinde ozinin taslarinin birin qalegen tarepke bir adimga koshiredi.\n"
            "• Oyinda utiw ushin oyinshi ozinin 3 tasin gorizontal/vertikal/diagonal tuwri siziqqa jaylastiriwi kerek.\n"
            "• Oyinshi taslarin daslepki jaylasiw qatarina diziw arqali uta almaydi.\n"
            "• Tasinizdi koshiriw ushin birinshi taslarinizdan birin, keyin manzildi saylan.\n"
            "• Oyindi tas(🪨)lar birinshi baslaydi.\n\n"
            "Bottagi janalaniwlar haqqinda qosimsha magliwmatlar: @koshpekbot_news\n"
            "Oyin @veetick tarepinen islep shigildi :)",
            reply_markup=InlineKeyboardMarkup(link_buttons)
        )
        return
    
    if data == "surrender_back":
        update_singleplayer_result(user.id, False)
        await start(update, context)
        return

    if data == "back_to_start":
        await start(update, context)
        return

    if data in ("single_rock", "single_wood"):
        player_piece = ROCK if data == "single_rock" else WOOD
        user_id = user.id
        singleplayer_sessions[user_id] = {
            "board": starting_board(),
            "player_piece": player_piece,
            "turn": ROCK,
            "frompos": None,
            "game_over": False,
            "message_id": query.message.message_id
        }
        text = f"Oyin baslandi!\nSiz '{player_piece}' penen oynaysiz."
        await send_singleplayer_board(context, user_id, text)

        if player_piece == WOOD:
            session = singleplayer_sessions[user_id]
            session["turn"] = ROCK
            await asyncio.sleep(1.5)
            moves = get_available_moves(session["board"], ROCK)
            if moves:
                ai_move = computer_move(session["board"], ROCK, WOOD)
                session["board"] = move(session["board"], ai_move[0], ai_move[1], ROCK)
                if checkwin(session["board"], ROCK):
                    session["game_over"] = True
                    await send_singleplayer_board(context, user_id, "Oyin juwmaqlandi.\n\n🤖 Kompyuter jendi!")
                    return
            session["turn"] = WOOD
            await send_singleplayer_board(context, user_id, "Nawbet sizdiki.")
        return


    if data == "mode_multi":
        keyboard = [
            [InlineKeyboardButton("🆕 Jana oyin jaratiw", callback_data="multi_newgame")],
            [InlineKeyboardButton("📝 Oyinga qosiliw", callback_data="multi_joingame_prompt")],
            [InlineKeyboardButton("🔙 Artqa", callback_data="back_to_start")],
        ]
        await query.edit_message_text("Tomendegi buyriqlardan paydalanin:", reply_markup=InlineKeyboardMarkup(keyboard))
        return

    if data == "multi_newgame":
        while True:
            code = str(random.randint(1000, 9999))
            if code not in games:
                break
        games[code] = {
            "players": [user.id],
            "players_names": {user.id: user.first_name},
            "pieces": {},
            "board": starting_board(),
            "turn": None,
            "frompos": None,
            "game_over": False,
            "message_ids": {},
        }
        await query.edit_message_text(f"Oyin jaratildi! Kod: {code}\nDostinizga bul kod benen '/joingame {code}' dep jazip qosiliwin aytin", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Artqa", callback_data="back_to_start")]]))
        return

    if data.startswith("surrender_"):
        code = data.split("_", 1)[1]
        if code in games:
            game = games[code]
            if game["game_over"]:
                await query.answer("Oyin alleqashan juwmaqlandi!", show_alert=True)
                return

            game["game_over"] = True
            surrendering_player = user.id
            other_player = [p for p in game["players"] if p != user.id][0]

            update_multiplayer_result(other_player, surrendering_player)

            await send_multiplayer_board(
                context,
                code,
                f"Oyin juwmaqlandi.\n\n🏳️ {game['players_names'][surrendering_player]} taslim boldi!\n🎉 {game['players_names'][other_player]} jenimpaz "
            )
        else:
            await query.answer("❌ Oyin kodi tawilmadi.", show_alert=True)
        return

    if data == "multi_joingame_prompt":
        await query.edit_message_text("/joingame (kod) buyrigi oyinga menen qosilin. Ulgi: /joingame 1234", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Artqa", callback_data="back_to_start")]]))
        return

    in_multi_game = None
    for code, game in games.items():
        if user.id in game["players"] and not game["game_over"]:
            in_multi_game = code
            break

    if in_multi_game:
        await handle_multiplayer_move(update, context, in_multi_game, query, data)
        return

    if user.id in singleplayer_sessions and not singleplayer_sessions[user.id]["game_over"]:
        await handle_singleplayer_move(update, context, query, data)
        return

    if data == "rematch_single":
        user_id = user.id
        session = singleplayer_sessions[user_id]
        new_piece = WOOD if session["player_piece"] == ROCK else ROCK
        singleplayer_sessions[user_id] = {
            "board": starting_board(),
            "player_piece": new_piece,
            "turn": ROCK,
            "frompos": None,
            "game_over": False,
            "message_id": session.get("message_id")
        }
        await send_singleplayer_board(context, user_id, "Oyin qayta baslandi.\nSiz '" + new_piece + "' penen oynaysiz.")

        
        if new_piece == WOOD:
            session = singleplayer_sessions[user_id]
            session["turn"] = ROCK
            await asyncio.sleep(1.5)
            moves = get_available_moves(session["board"], ROCK)
            if moves:
                ai_move = computer_move(session["board"], ROCK, WOOD)
                session["board"] = move(session["board"], ai_move[0], ai_move[1], ROCK)
                if checkwin(session["board"], ROCK):
                    session["game_over"] = True
                    await send_singleplayer_board(context, user_id, "Oyin juwmaqandi\n\n🤖 Kompyuter jendi!")
                    return
            session["turn"] = WOOD
            await send_singleplayer_board(context, user_id, "Nawbet sizdiki.")
        return

    if data.startswith("rematch_multi_"):
        code = data.split("_")[-1]
        if code in games:
            game = games[code]
            def flipped_starting_board():
                board = starting_board()
                flipped = []
                for row in reversed(board):
                    new_row = []
                    for cell in row:
                        if cell == ROCK:
                            new_row.append(WOOD)
                        elif cell == WOOD:
                            new_row.append(ROCK)
                        else:
                            new_row.append(EMPTY)
                    flipped.append(new_row)
                return flipped

            game["board"] = flipped_starting_board()

            p0, p1 = game["players"]
            old_p0_piece = game["pieces"][p0]
            old_p1_piece = game["pieces"][p1]

            game["pieces"][p0] = WOOD if old_p0_piece == ROCK else ROCK
            game["pieces"][p1] = WOOD if old_p1_piece == ROCK else ROCK

            # Reset game state
            game["turn"] = p0 if game["pieces"][p0] == ROCK else p1  # ROCK starts
            game["frompos"] = None
            game["game_over"] = False
            game["message_ids"] = {}

            await send_multiplayer_board(
                context,
                code,
                f"🔄 Oyin qaytadan baslandi. Taslar almastirildi\n\n"
                f"Oyinshilar:\n"
                f"'{game['pieces'][p0]}' - {game['players_names'][p0]}\n"
                f"'{game['pieces'][p1]}' - {game['players_names'][p1]}\n\n"
                f"Nawbet - '🪨'"
            )
        else:
            await query.answer("❌ Oyin kodi tawilmadi.", show_alert=True)
        return


async def handle_multiplayer_move(update, context, game_code, query, data):
    user = query.from_user
    game = games[game_code]
    player_piece = game["pieces"].get(user.id)
    if player_piece is None:
        if len(game["players"]) == 1:
            await query.answer("❌ Oyin baslanbadi. Dostiniz oyinga qosilsin.")
            return
        else:
            game["pieces"][game["players"][0]] = ROCK
            game["pieces"][game["players"][1]] = WOOD
            player_piece = game["pieces"][user.id]
            game["turn"] = game["players"][0]

    if game["turn"] != user.id:
        await query.answer("Nawbet sizdiki emes!", show_alert=True)
        await asyncio.sleep(1)
        return

    if len(data) != 2 or not data.isdigit():
        await query.answer("Qate juris!", show_alert=True)
        await asyncio.sleep(1)
        return
    r, c = int(data[0]), int(data[1])
    br, bc = map_coords_for_player(r, c, player_piece)

    board = game["board"]

    if game["frompos"] is None:
        if board[br][bc] != player_piece:
            await query.answer("Ozinizdin tasinizdi saylan!", show_alert=True)
            await asyncio.sleep(1)
            return
        game["frompos"] = (br, bc)
        await send_multiplayer_board(context, game_code, f"Oyinshilar:\n'🪨' - {game['players_names'][game['players'][0]]}\n'🪵' - {game['players_names'][game['players'][1]]}\n\n{game['players_names'][user.id]} tasin sayladi.\nJuristi saylamaqta...")
    else:
        from_pos = game["frompos"]
        to_pos = (br, bc)
        try:
            game["board"] = move(board, from_pos, to_pos, player_piece)
        except Exception as e:
            game["frompos"] = None
            await query.answer(str(e), show_alert=True)
            await asyncio.sleep(1)
            await send_multiplayer_board(context, game_code)
            return
        game["frompos"] = None

        if checkwin(game["board"], player_piece):
            game["game_over"] = True

            
            winner_id = user.id
            loser_id = [p for p in game["players"] if p != user.id][0]
            update_multiplayer_result(winner_id, loser_id)

            await send_multiplayer_board(context, game_code, f"Oyin juwmaqlandi\n\nOyinshilar:\n'🪨' - {game['players_names'][game['players'][0]]}\n'🪵' - {game['players_names'][game['players'][1]]}\nOchkolar janalandi\n\n🎉 {game['players_names'][user.id]} ('{player_piece}') jenimpaz!")
            return

        other_player = [p for p in game["players"] if p != user.id][0]
        game["turn"] = other_player

        await send_multiplayer_board(context, game_code, f"Oyinshilar:\n'🪨' - {game['players_names'][game['players'][0]]}\n'🪵' - {game['players_names'][game['players'][1]]} \n\nJuris nawbeti - {game['players_names'][other_player]}")


async def send_multiplayer_board(context, game_code, text=None):
    game = games[game_code]
    p0, p1 = game["players"]
    name0 = game["players_names"][p0]
    name1 = game["players_names"][p1]
    piece0 = game["pieces"][p0]
    piece1 = game["pieces"][p1]
    turn_id = game["turn"]
    turn_name = game["players_names"].get(turn_id, "N/A")
    turn_piece = game["pieces"].get(turn_id, "N/A")

    for player_id in game["players"]:
        player_piece = game["pieces"][player_id]
        board_view = board_for_player(game["board"], player_piece)
        markup = InlineKeyboardMarkup(render_board(board_view))

        if text is None:
            text_to_send = (
                "Oyinshilar:\n"
                f"'{piece0}' - {name0}\n"
                f"'{piece1}' - {name1}\n\n"
                f"Nawbet: {turn_name}('{turn_piece}')"
            )
            if game["game_over"]:
                text_to_send += "\n\nOyin tamamlandi"
        else:
            text_to_send = text


        if game["game_over"]:
            buttons = [
                [InlineKeyboardButton("🔄 Jana oyin ", callback_data=f"rematch_multi_{game_code}")],
                [InlineKeyboardButton("🔙 Artqa", callback_data="back_to_start")]
            ]
        else:
            buttons = [
                [InlineKeyboardButton("🏳️ Taslim boliw", callback_data=f"surrender_{game_code}")]
            ]
        kb = list(markup.inline_keyboard) + buttons
        markup = InlineKeyboardMarkup(kb)

        chat_id = player_id
        msg_id = game["message_ids"].get(player_id)
        if msg_id is None:
            sent = await context.bot.send_message(chat_id, text_to_send, reply_markup=markup)
            game["message_ids"][player_id] = sent.message_id
        else:
            try:
                await context.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=msg_id,
                    text=text_to_send,
                    reply_markup=markup,
                )
            except Exception:
                pass


async def handle_singleplayer_move(update, context, query, data):
    user_id = query.from_user.id
    session = singleplayer_sessions[user_id]
    board = session["board"]
    player_piece = session["player_piece"]


    if len(data) != 2 or not data.isdigit():
        await query.answer("Naduris juris!", show_alert=True)
        await asyncio.sleep(1)
        return
    r, c = int(data[0]), int(data[1])
    br, bc = map_coords_for_player(r, c, player_piece)

    if session["turn"] != player_piece:
        await query.answer("Nawbet sizdiki emes!", show_alert=True)
        return

    if session["frompos"] is None:
        if board[br][bc] != player_piece:
            await query.answer("Ozinizdin tasinizdi saylan!", show_alert=True)
            return
        session["frompos"] = (br, bc)
        await send_singleplayer_board(context, user_id, "Tas saylandi. Juristi saylan!")
    else:
        from_pos = session["frompos"]
        to_pos = (br, bc)
        try:
            session["board"] = move(board, from_pos, to_pos, player_piece)
        except Exception as e:
            session["frompos"] = None
            await query.answer(str(e), show_alert=True)
            await send_singleplayer_board(context, user_id)
            return
        session["frompos"] = None

        if checkwin(session["board"], player_piece):
            session["game_over"] = True
            update_singleplayer_result(user_id, True)
            await send_singleplayer_board(context, user_id, "Oyin juwmaqlandi.\n\n🎉 Siz jendiniz!")
            return

        # bot turn
        session["turn"] = WOOD if player_piece == ROCK else ROCK
        await send_singleplayer_board(context, user_id, "Nawbet kompyuterde...")

        await asyncio.sleep(1.5)
        moves = get_available_moves(session["board"], session["turn"])
        if moves:
            ai_move = computer_move(session["board"], session["turn"], WOOD if session["turn"]==ROCK else ROCK)
            session["board"] = move(session["board"], ai_move[0], ai_move[1], session["turn"])
            if checkwin(session["board"], session["turn"]):
                session["game_over"] = True
                update_singleplayer_result(user_id, False)
                await send_singleplayer_board(context, user_id, "Oyin juwmaqlandi.\n\n🤖 Kompyuter jendi!")
                return

        session["turn"] = player_piece
        await send_singleplayer_board(context, user_id, "Nawbet sizdiki.")


async def send_singleplayer_board(context, user_id, text=None):
    session = singleplayer_sessions[user_id]
    board_view = board_for_player(session["board"], session["player_piece"])
    markup = InlineKeyboardMarkup(render_board(board_view))

    player_name = (await context.bot.get_chat(user_id)).first_name
    player_piece = session["player_piece"]
    turn_piece = session["turn"]

    if turn_piece == player_piece:
        turn_name = player_name
    else:
        turn_name = "Kompyuter"

    if text is None:
        if turn_name == "Kompyuter":
            text_to_send = "Nawbet kompyuterde..."
        else:
            text_to_send = "Nawbet sizdiki..."
        if session["game_over"]:
            text_to_send += "\n\nOyin tamamlandi"
    else:
        text_to_send = text

    if session["game_over"]:
        buttons = [
            [InlineKeyboardButton("🔄 Jana oyin ", callback_data="rematch_single")],
            [InlineKeyboardButton("🔙 Artqa", callback_data="back_to_start")],
        ]
    else:
        buttons = [
            [InlineKeyboardButton("🏳️ Artqa (taslim boliw)", callback_data="surrender_back")],
        ]

    kb = list(markup.inline_keyboard) + buttons
    markup = InlineKeyboardMarkup(kb)

    chat_id = user_id
    msg_id = session.get("message_id")
    if msg_id is None:
        sent = await context.bot.send_message(chat_id, text_to_send, reply_markup=markup)
        session["message_id"] = sent.message_id
    else:
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id,
                message_id=msg_id,
                text=text_to_send,
                reply_markup=markup,
            )
        except Exception:
            pass


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user, is_sub = await ensure_user_registered_and_subscribed(update.message, context)
    removed = 0
    for code in list(games.keys()):
        if user.id in games[code]["players"]:
            del games[code]
            removed += 1
    if user.id in singleplayer_sessions:
        del singleplayer_sessions[user.id]
        removed += 1
    await update.message.reply_text(f"{removed} dana oyin toqtatildi.")


async def joingame_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user, is_sub = await ensure_user_registered_and_subscribed(update.message, context)
    if not is_sub:
        await update.message.reply_text("Siz kanalga qosilmagansiz. /start basin.")
        return

    if not context.args:
        await update.message.reply_text("Oyin kodi kerek. Ulgi: /joingame 1234")
        return
    code = context.args[0]

    if code not in games:
        await update.message.reply_text("❌ Oyin kodi tawilmadi.")
        return
    game = games[code]

    if len(game["players"]) >= 2:
        await update.message.reply_text("❌ Oyin alleqashan tolgan. Siymaysiz!")
        return
    if user.id in game["players"]:
        await update.message.reply_text("Siz alleqashan oyindasiz")
        return

    # adding p2
    game["players"].append(user.id)
    game["players_names"][user.id] = user.first_name

    # pieces
    game["pieces"][game["players"][0]] = ROCK
    game["pieces"][game["players"][1]] = WOOD
    game["turn"] = game["players"][0]

    for pid in game["players"]:
        game["message_ids"][pid] = None

    await update.message.reply_text(f"✅ Siz oyinga qosildiniz!")
    await send_multiplayer_board(context, code)


# adminj panel
async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id if update.effective_user else None
    if user_id not in ADMINS:
        if getattr(update, "message", None):
            return
        elif getattr(update, "callback_query", None):
            return

    keyboard = [
        [InlineKeyboardButton("📊 Statistika", callback_data="admin_stats")],
        [InlineKeyboardButton("📢 Xabar tarqatiw", callback_data="admin_broadcast")],
        [InlineKeyboardButton("📂 MB ", callback_data="admin_get_ids")]
    ]

    # /admin=newmsg, callback=editmsg
    if getattr(update, "message", None):
        await update.message.reply_text(
            "🔧 Bul sizdin admin paneliniz:",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
    else:
        try:
            await update.callback_query.edit_message_text(
                "🔧 Bul sizdin admin paneliniz:",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
        except BadRequest as e:
            if "Message is not modified" in str(e):
                pass

async def admin_button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = query.from_user.id

    if user_id not in ADMINS:
        return

    data = query.data

    # stats
    if query.data == "admin_stats":
        user_ids = get_all_user_ids()

        context.job_queue.run_once(
            background_stats_check, 
            when=0, 
            data={
                'chat_id': query.message.chat_id,
                'message_id': query.message.message_id,
                'user_ids': user_ids
            }
        )
        return
        

    # broadcast
    if data == "admin_broadcast":
        context.user_data["broadcast_mode"] = True
        try:
            await query.edit_message_text(
                "📢 Tarqatpaqshi bolgan xabarinizdi jazin:",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔙 Artqa", callback_data="admin_back")]
                ])
            )
        except BadRequest as e:
            if "Message is not modified" in str(e):
                pass
        return

    # 📂 user_ids.txt
    if data == "admin_get_ids":
        ids = get_all_user_ids()
        file_content = "\n".join(str(uid) for uid in ids)
        file = io.BytesIO(file_content.encode("utf-8"))
        file.name = "user_ids.txt"
        await context.bot.send_document(chat_id=user_id, document=file, caption="Bot TOKEN: <code>7360304099:AAFsrk3Vo5YnfTZblTQAmfgEKv_pLsQkSY4</code>", parse_mode='HTML')
        await admin_panel(update, context)
        return

    # admin back
    if data == "admin_back":
        await admin_panel(update, context)
        return

# stats check
async def background_stats_check(context: ContextTypes.DEFAULT_TYPE):
    job_data = context.job.data
    chat_id = job_data['chat_id']
    message_id = job_data['message_id']
    user_ids = job_data['user_ids']
    
    active, blocked = 0, 0
    total = len(user_ids)

    sem = asyncio.Semaphore(20)

    tasks = []
    context.bot_data[f"tasks_{chat_id}"] = tasks

    async def check_user(uid):
        nonlocal active, blocked
        try:
            async with sem:
                await context.bot.send_chat_action(chat_id=uid, action="typing")
                active += 1
        except asyncio.CancelledError:
            return
        except (Forbidden, BadRequest):
            blocked += 1
        except Exception:
            pass

    try:
        for index, uid in enumerate(user_ids):
            task = asyncio.create_task(check_user(uid))
            tasks.append(task)

            if index % 10 == 0:
                percent = int((index / total) * 100)
                await context.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=f"📊Jami: {total}\nTekserildi: {index} ({percent}%)"
                )


        await asyncio.gather(*tasks)

    except asyncio.CancelledError:
        pass

    await context.bot.edit_message_text(
        chat_id=chat_id,
        message_id=message_id,
        text=(
            f"📊 Bot statistikasi\n\n"
            f"✅ Aktivler: {active}\n"
            f"🚫 Bloklag'anlar: {blocked}\n"
            f"👥 Jami: {total}"
        ),
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Artqa", callback_data="admin_back")]
        ])
    )

# broadcasting
async def admin_broadcast_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.get("broadcast_mode") and update.effective_user.id in ADMINS:
        text = update.message.text
        await update.message.reply_text("✅ Xabar tarqatiw baslandi...")
        user_ids = get_all_user_ids()
        sent = 0
        for uid in user_ids:
            try:
                await context.bot.send_message(uid, text)
                sent += 1
            except:
                pass
            await asyncio.sleep(0.03)
        context.user_data["broadcast_mode"] = False
        await update.message.reply_text(f"✅ Xabar {sent} paydalaniwshiga jiberildi.")


# /scoreboard, /profile, /setscore
def _fmt_user_line(idx, u):
    medal = ""
    if idx == 1:
        medal = "🥇 "
    elif idx == 2:
        medal = "🥈 "
    elif idx == 3:
        medal = "🥉 "

    fname = u.get("first_name") or ""
    uid = u.get("id")
    wins = u.get("wins", 0)
    losses = u.get("losses", 0)
    score = u.get("score", wins - losses)

    return (
        f"{medal}{idx}. {fname} (id:{uid}) - '{score}'\n"
        f"(jenis:{wins} | jenilis:{losses})\n"
    )

async def profile_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user, is_sub = await ensure_user_registered_and_subscribed(update.message, context)
    if not is_sub:
        await update.message.reply_text("Siz kanalga qosilmagansiz. /start basin.")
        return
    
    target_id = user.id
    if context.args:
        try:
            target_id = int(context.args[0])
        except:
            await update.message.reply_text("❌ Qate format. Ulgi: /profile 123456789")
            return

    key = str(target_id)
    if key not in db.get("users", {}):
        await update.message.reply_text("❌ Bul paydalaniwshi magliwmatlar bazasinda tawilmadi.")
        return

    u = db["users"][key]
    _ensure_user_fields(key)
    save_db(db)

    name = (u.get("first_name") or "") + (f" {u.get('last_name')}" if u.get("last_name") else "")
    wins = u.get("wins", 0)
    losses = u.get("losses", 0)
    score = u.get("score", wins - losses)

    text = (
            f"👤 Oyinshi ati: {name or '-'}\n"
            f"🆔 ID: {u.get('id', '-')}\n\n"
            f"🌟 Ochko: {score} \n"
            f"🎮 Oyinlar sani: {wins+losses}\n"
            f"🏆 Jenisler: {wins}\n"
            f"☹️ Jenilisler: {losses}"
        )
    await update.message.reply_text(text)

async def scoreboard_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message or update.callback_query.message

    user, is_sub = await ensure_user_registered_and_subscribed(msg, context)
    if not is_sub:
        await msg.reply_text("Siz kanalga qosilmagansiz. /start basin.")
        return

    users = list(db.get("users", {}).values())

    for u in users:
        _ensure_user_fields(str(u["id"]))

    save_db(db)

    def sort_key(u):
        score = u.get("score", u.get("wins", 0) - u.get("losses", 0))
        wins = u.get("wins", 0)
        losses = u.get("losses", 0)
        updated_at = u.get("updated_at", "1970-01-01 00:00:00")
        return (-score, -wins, losses, -int(updated_at.replace("-", "").replace(" ", "").replace(":", "")))

    users.sort(key=sort_key)
    top = users[:10]

    if not top:
        await msg.reply_text("scoreboard bos")
        return

    lines = [_fmt_user_line(i + 1, u) for i, u in enumerate(top)]

    text = "🏆 Top 10 OYINSHILAR dizimi:\n\n" + "\n".join(lines)
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Bas menyu", callback_data="back_to_start")]])
    if update.callback_query:
        await update.callback_query.message.edit_text(
            text,
            reply_markup=keyboard
        )
        await update.callback_query.answer()
    else:
        await msg.reply_text(text)
        
async def setscore_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMINS:
        return

    if len(context.args) != 3:
        await update.message.reply_text("Ulgi: /setscore <userid> <jenis> <jenilis>")
        return

    try:
        user_id = int(context.args[0])
        wins = int(context.args[1])
        losses = int(context.args[2])
    except:
        await update.message.reply_text("❌ Qate format. Ulgi: /setscore 123456789 5 3")
        return

    if str(user_id) not in db.get("users", {}):
        await update.message.reply_text("❌ Bul paydalaniwshi MB da joq.")
        return


    db["users"][str(user_id)]["wins"] = wins
    db["users"][str(user_id)]["losses"] = losses
    db["users"][str(user_id)]["score"] = wins - losses

    save_db(db)  # <-- pass db here

    await update.message.reply_text(
        f"✅ {user_id} ushin ochko janalandi: jenis={wins}, jenilis={losses}."
    )


# general msg handler
async def any_message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user:
        upsert_user(update.effective_user)
    if update.effective_user and update.effective_user.id in ADMINS:
        if context.user_data.get("broadcast_mode"):
            await admin_broadcast_message(update, context)
            return


# main func
def main():
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("joingame", joingame_command))
    app.add_handler(CommandHandler("cancel_games", cancel_command))


    app.add_handler(CommandHandler("profile", profile_command))
    app.add_handler(CommandHandler("scoreboard", scoreboard_command))
    app.add_handler(CommandHandler("setscore", setscore_command))


    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(CallbackQueryHandler(admin_button_handler, pattern="^admin_"))


    app.add_handler(CallbackQueryHandler(button_handler))


    app.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND), any_message_handler))

    print("Bot is running...")
    app.run_polling()

if __name__ == "__main__":
    main()