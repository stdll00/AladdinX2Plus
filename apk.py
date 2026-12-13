"""Read binary APK manifests and bounded split uploads."""
import json
import re
import struct
import tempfile
import zipfile

MAX_UPLOAD = 128 * 1024 * 1024
MAX_SPLITS = 64
MAX_MANIFEST = 1024 * 1024
CHUNK = 128 * 1024
PACKAGE = re.compile(r"[a-zA-Z][a-zA-Z0-9_]*(?:\.[a-zA-Z][a-zA-Z0-9_]*)+\Z")


def package_name(value):
    if not isinstance(value, str) or not PACKAGE.fullmatch(value):
        raise ValueError("APK のパッケージ名が正しくありません")
    return value


def apk_details(file):
    """Read package, versionCode and split name from the binary Android manifest."""
    def u32(buffer, offset):
        return struct.unpack_from("<I", buffer, offset)[0]

    def chunks(data):
        offset = 8
        while offset < len(data):
            kind, header, size = struct.unpack_from("<HHI", data, offset)
            if not 8 <= header <= size <= len(data) - offset:
                raise ValueError()
            yield kind, header, data[offset:offset + size]
            offset += size

    try:
        with zipfile.ZipFile(file) as apk:
            entry = apk.getinfo("AndroidManifest.xml")
            if entry.file_size > MAX_MANIFEST:
                raise ValueError()
            data = apk.read(entry)
        if struct.unpack_from("<HHI", data) != (3, 8, len(data)):
            raise ValueError()
        pool = None
        for kind, header, chunk in chunks(data):
            if kind == 1 and header >= 28:
                pool = chunk
                count, flags, start = u32(pool, 8), u32(pool, 16), u32(pool, 20)
                if not header + count * 4 <= start < len(pool):
                    raise ValueError()
                pool_header = header
            if kind != 0x102:
                continue
            if pool is None or header != 16:
                raise ValueError()

            def string(index):
                if index >= count:
                    raise ValueError()
                offset = start + u32(pool, pool_header + 4 * index)
                if flags & 0x100:
                    offset += 2 if pool[offset] & 128 else 1
                    length = pool[offset]
                    offset += 1
                    if length & 128:
                        length = (length & 127) * 256 + pool[offset]
                        offset += 1
                    encoding = "utf-8"
                else:
                    length = struct.unpack_from("<H", pool, offset)[0]
                    offset += 2
                    if length & 0x8000:
                        length = ((length & 0x7fff) << 16) + struct.unpack_from("<H", pool, offset)[0]
                        offset += 2
                    length *= 2
                    encoding = "utf-16-le"
                if offset + length > len(pool):
                    raise ValueError()
                return pool[offset:offset + length].decode(encoding)

            if string(u32(chunk, 20)) != "manifest":
                raise ValueError()
            start_at, stride, count_attrs = struct.unpack_from("<HHH", chunk, 24)
            if stride < 20 or start_at < 20 or 16 + start_at + stride * count_attrs > len(chunk):
                raise ValueError()
            attributes = {}
            for offset in range(16 + start_at, 16 + start_at + stride * count_attrs, stride):
                ns, name, raw, _, _, data_type, value = struct.unpack_from("<IIIHBBI", chunk, offset)
                name = string(name)
                if name in ("package", "split") and ns == 0xffffffff and data_type == 3:
                    attributes[name] = string(raw if raw != 0xffffffff else value)
                if (name in ("versionCode", "versionCodeMajor") and ns != 0xffffffff
                        and string(ns) == "http://schemas.android.com/apk/res/android"):
                    if data_type in (16, 17):
                        attributes[name] = value
            version = attributes.get("versionCode")
            if version is not None:
                version |= attributes.get("versionCodeMajor", 0) << 32
            return package_name(attributes.get("package")), version, attributes.get("split")
    except (KeyError, ValueError, IndexError, struct.error, RuntimeError, OSError, zipfile.BadZipFile):
        pass
    raise ValueError("APK からパッケージ名を取得できません。.apk ファイルを選択してください")


def receive_file(source, file, size):
    while size:
        chunk = source.read(min(size, CHUNK))
        if not chunk:
            raise ValueError("アップロードが途中で切断されました")
        file.write(chunk)
        size -= len(chunk)
    file.flush()


def split_inputs(stack, source, length, archive):
    if archive:
        container = stack.enter_context(tempfile.TemporaryFile())
        receive_file(source, container, length)
        bundle = stack.enter_context(zipfile.ZipFile(container))
        files = [entry for entry in bundle.infolist()
                 if not entry.is_dir() and entry.filename.lower().endswith(".apk")]
        if (not 2 <= len(files) <= MAX_SPLITS or any(not entry.file_size for entry in files)
                or sum(entry.file_size for entry in files) > MAX_UPLOAD):
            raise ValueError("分割アーカイブは APK 2〜64 個、展開後の合計 128 MiB 以下にしてください")
        return [(entry.file_size, stack.enter_context(bundle.open(entry))) for entry in files]
    header = source.read(4)
    if len(header) != 4:
        raise ValueError("分割 APK のヘッダーがありません")
    metadata_size = int.from_bytes(header, "big")
    if not 0 < metadata_size <= min(4096, length - 4):
        raise ValueError("分割 APK のヘッダーが正しくありません")
    sizes = json.loads(source.read(metadata_size))
    if (not isinstance(sizes, list) or not 2 <= len(sizes) <= MAX_SPLITS
            or any(type(size) is not int or not 0 < size <= MAX_UPLOAD for size in sizes)
            or sum(sizes) != length - 4 - metadata_size):
        raise ValueError("ベース APK と分割 APK のサイズを確認してください")
    return [(size, source) for size in sizes]
