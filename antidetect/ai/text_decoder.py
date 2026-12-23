import codecs
import locale


class TextDecoder:
    """
    Decoder of text files that another program has saved.
    """

    @staticmethod
    def decode(content: bytes) -> str | None:
        """
        Decode UTF-8, UTF-16 with its mark or the code page of Windows, None for any other letters.
        """
        encodings: list[str] = ['utf-8-sig', locale.getencoding()]
        # The Notepad of Windows calls it «Unicode».
        if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            encodings = ['utf-16']
        for encoding in encodings:
            try:
                return content.decode(encoding)

            except UnicodeDecodeError:
                continue

        return None
