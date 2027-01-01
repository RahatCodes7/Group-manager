"""Tic-tac-toe coverage: pure board logic + full DB game flow.

Pure helpers (check_winner/is_draw/display_board/now) run anywhere. The
lobby -> join -> game -> moves -> win/draw -> scores flow needs PostgreSQL
(lobby/game/score tables) and skips cleanly without DATABASE_URL.
"""
import os
import unittest

import tictactoe

_HAS_DB = bool(os.getenv("DATABASE_URL", "").strip())
CHAT = "-100880555001"
CHAT_DRAW = "-100880555002"
P1, P2, P3 = "880555001", "880555002", "880555003"


class PureLogicTests(unittest.TestCase):
    def test_winner_all_lines(self):
        wins = ["XXX......", "...XXX...", "......XXX",
                "X..X..X..", ".X..X..X.", "..X..X..X",
                "X...X...X", "..X.X.X.."]
        for board in wins:
            self.assertEqual(tictactoe.check_winner(board), "X", board)
        self.assertEqual(tictactoe.check_winner("OOO......"), "O")

    def test_no_winner_and_draw_detection(self):
        self.assertIsNone(tictactoe.check_winner("........."))
        self.assertIsNone(tictactoe.check_winner("XOXOOXXXO"))  # full, no line? verify below
        self.assertFalse(tictactoe.is_draw("XOX......"))
        self.assertTrue(tictactoe.is_draw("XOXOOXXXO"))

    def test_display_board_renders_symbols_and_numbers(self):
        out = tictactoe.display_board("X.O......")
        self.assertIn("❌", out)
        self.assertIn("⭕", out)
        self.assertIn("✨", out)
        self.assertEqual(len(out.splitlines()), 3)
        empty = tictactoe.display_board(".........")
        self.assertEqual(empty.count("✨"), 9)

    def test_now_format(self):
        from datetime import datetime
        datetime.strptime(tictactoe.now(), "%Y-%m-%d %H:%M:%S")  # must parse


def _cleanup(chat):
    from database import db
    with db.lock:
        c = db.conn.cursor()
        for table in ("ttt_lobbies", "ttt_games", "ttt_scores"):
            c.execute(f"DELETE FROM {table} WHERE chat_id = %s", (str(chat),))
        db.conn.commit()


@unittest.skipUnless(_HAS_DB, "DATABASE_URL not set — PostgreSQL integration test")
class GameFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tictactoe.init_db()
        _cleanup(CHAT)
        _cleanup(CHAT_DRAW)

    @classmethod
    def tearDownClass(cls):
        _cleanup(CHAT)
        _cleanup(CHAT_DRAW)

    def _started_game(self, chat=CHAT):
        gid = tictactoe.create_lobby(chat, P1, "One")
        self.assertTrue(gid)
        ok, _ = tictactoe.join_lobby(gid, P2, "Two")
        self.assertTrue(ok)
        self.assertTrue(tictactoe.create_game_from_lobby(gid))
        return gid

    def test_init_db_recreates_tables_after_drop(self):
        # tictactoe.init_db() delegates to the single Database schema
        # definition (database._create_ttt_tables); dropping the tables
        # and re-initializing must restore a working game flow.
        from database import db
        with db.lock:
            c = db.conn.cursor()
            for table in ("ttt_lobbies", "ttt_games", "ttt_scores"):
                c.execute(f"DROP TABLE IF EXISTS {table}")
            db.conn.commit()
        tictactoe.init_db()
        gid = self._started_game()
        self.assertTrue(tictactoe.get_game(gid))

    def test_lobby_join_rules(self):
        gid = tictactoe.create_lobby(CHAT, P1, "One")
        self.assertTrue(gid)
        ok, msg = tictactoe.join_lobby(gid, P1, "One")
        self.assertFalse(ok)
        self.assertIn("already Player 1", msg)
        ok, _ = tictactoe.join_lobby(gid, P2, "Two")
        self.assertTrue(ok)
        ok, _ = tictactoe.join_lobby(gid, P3, "Three")
        self.assertFalse(ok, "third player joined a full game")

    def test_move_rules_and_win_updates_scores(self):
        gid = self._started_game()
        game = tictactoe.get_game(gid)
        self.assertEqual(game["status"], "ACTIVE")

        board, msg = tictactoe.make_move(gid, P3, 0)
        self.assertIsNone(board)
        self.assertIn("not a player", msg)

        board, msg = tictactoe.make_move(gid, P2, 0)   # X moves first
        self.assertIsNone(board)
        self.assertIn("Not your turn", msg)

        board, msg = tictactoe.make_move(gid, P1, 9)
        self.assertIsNone(board)
        self.assertIn("Invalid cell", msg)

        board, msg = tictactoe.make_move(gid, P1, 0)
        self.assertEqual("".join(board)[0], "X")

        board, msg = tictactoe.make_move(gid, P2, 0)
        self.assertIsNone(board)
        self.assertIn("occupied", msg)

        tictactoe.make_move(gid, P2, 3)
        tictactoe.make_move(gid, P1, 1)
        tictactoe.make_move(gid, P2, 4)
        board, msg = tictactoe.make_move(gid, P1, 2)   # top row XXX
        self.assertIn("wins", msg)

        game = tictactoe.get_game(gid)
        self.assertEqual(game["status"], "PLAYER_X_WON")
        self.assertEqual(game["winner"], "X")

        board, msg = tictactoe.make_move(gid, P2, 5)
        self.assertIsNone(board)
        self.assertIn("PLAYER_X_WON", msg)

        scores = {r["user_id"]: r for r in tictactoe.get_scores(CHAT)}
        self.assertEqual(scores[P1]["wins"], 1)
        self.assertEqual(scores[P1]["games_played"], 1)
        self.assertEqual(scores[P1]["total_points"], 20)
        self.assertEqual(scores[P2]["losses"], 1)
        self.assertEqual(scores[P2]["games_played"], 1)

    def test_draw_game(self):
        gid = self._started_game(CHAT_DRAW)
        # X:0 O:1 X:2 O:4 X:3 O:5 X:7 O:6 X:8 -> full board, no line
        moves = [(P1, 0), (P2, 1), (P1, 2), (P2, 4), (P1, 3),
                 (P2, 5), (P1, 7), (P2, 6), (P1, 8)]
        msg = ""
        for pid, pos in moves:
            board, msg = tictactoe.make_move(gid, pid, pos)
            self.assertIsNotNone(board, f"move {pid}@{pos} rejected: {msg}")
        self.assertIn("Draw", msg)
        game = tictactoe.get_game(gid)
        self.assertEqual(game["status"], "DRAW")
        scores = {r["user_id"]: r for r in tictactoe.get_scores(CHAT_DRAW)}
        self.assertEqual(scores[P1]["draws"], 1)
        self.assertEqual(scores[P2]["draws"], 1)


if __name__ == "__main__":
    unittest.main()
