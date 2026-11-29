import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from filter_media import serialize_filter, send_filter


class FilterMediaTests(unittest.TestCase):
    def test_supported_media_round_trip(self):
        for attribute, kind, method, captioned in (
            ('photo', 'photo', 'send_photo', True),
            ('sticker', 'sticker', 'send_sticker', False),
            ('animation', 'gif', 'send_animation', True),
            ('video', 'video', 'send_video', True),
            ('voice', 'voice', 'send_voice', True),
            ('audio', 'audio', 'send_audio', True),
            ('video_note', 'video_note', 'send_video_note', False),
            ('document', 'document', 'send_document', True),
        ):
            with self.subTest(kind=kind):
                media = SimpleNamespace(file_id='file')
                content = SimpleNamespace(**{attribute: [media] if attribute == 'photo' else media}, caption='caption')
                data = serialize_filter(content)
                self.assertEqual(data['type'], kind)
                bot = Mock()
                send_filter(bot, SimpleNamespace(chat=SimpleNamespace(id=42), message_id=12), data)
                kwargs = {'reply_to_message_id': 12}
                if captioned:
                    kwargs['caption'] = 'caption'
                getattr(bot, method).assert_called_once_with(42, 'file', **kwargs)

    def test_text_unsupported_and_legacy_gif(self):
        self.assertEqual(serialize_filter(SimpleNamespace(text='hello')), {'type': 'text', 'text': 'hello'})
        self.assertIsNone(serialize_filter(SimpleNamespace()))
        bot = Mock()
        msg = SimpleNamespace(chat=SimpleNamespace(id=1), message_id=2)
        send_filter(bot, msg, {'type': 'text', 'text': 'hello'})
        bot.reply_to.assert_called_once_with(msg, 'hello')
        send_filter(bot, msg, {'type': 'gif', 'file_id': 'old'})
        bot.send_animation.assert_called_once_with(1, 'old', caption=None, reply_to_message_id=2)

    def test_animation_precedes_document(self):
        message = SimpleNamespace(animation=SimpleNamespace(file_id='gif'), document=SimpleNamespace(file_id='doc'))
        self.assertEqual(serialize_filter(message)['type'], 'gif')


if __name__ == '__main__':
    unittest.main()
