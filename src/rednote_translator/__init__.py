"""Free, fully local RedNote (Xiaohongshu) video translator.

The pipeline downloads a RedNote video, OCRs the burned-in Japanese captions,
blurs them, transcribes and translates the Japanese speech, synthesises an
English voice-over, renders English subtitles and encodes a final MP4 - all
with free, open-source tools and no API keys.
"""

__version__ = "1.0.0"
