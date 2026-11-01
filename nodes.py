import os
import io
import json
import hashlib
import math
import re
import time
import random
import urllib.request
import urllib.error

import numpy as np
import torch
import yaml
import requests
from PIL import Image, ImageOps, ImageSequence

import folder_paths
import comfy.sd
import comfy.utils
from comfy.cli_args import args


MIME_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
}


HOSTS = {
    "0x0.st": {
        "url": "https://0x0.st",
        "expiry": {
            "1h": "1", "12h": "12", "24h": "24", "72h": "72",
        },
    },
    "uguu.se": {
        "url": "https://uguu.se/upload?output=json",
        "expiry": None,
    },
    "litterbox.catbox.moe": {
        "url": "https://litterbox.catbox.moe/resources/internals/api.php",
        "expiry": {
            "1h": "1h", "12h": "12h", "24h": "24h", "72h": "72h",
        },
    },
}


RETRY_DELAY = 2


class ImageUpload:

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "image": ("IMAGE",),
                "host": (list(HOSTS.keys()), {"default": "0x0.st"}),
                "file_name": ("STRING", {
                    "default": "comfyui_image",
                    "multiline": False,
                }),
                "image_format": (["png", "jpg", "jpeg", "webp", "gif"], {
                    "default": "png",
                }),
                "expiry_time": (["1h", "12h", "24h", "72h"], {
                    "default": "24h",
                }),
                "retry": ("INT", {
                    "default": 2,
                    "min": 0,
                    "max": 5,
                    "step": 1,
                }),
                "fallback_host": (FALLBACK_HOSTS_HOST, {"default": "None"}),
                "enable_upload": ("BOOLEAN", {
                    "default": True,
                    "label_on": "上传",
                    "label_off": "禁用",
                }),
            },
        }

    RETURN_TYPES = ("STRING", "STRING", "BOOLEAN")
    RETURN_NAMES = ("url", "status", "success")
    FUNCTION = "upload"
    CATEGORY = "ABC/image"
    DESCRIPTION = "上传图片到 0x0.st / uguu.se / litterbox.catbox.moe (临时文件托管，支持重试和回退)"

    @classmethod
    def VALIDATE_INPUTS(cls, host, expiry_time):
        host_cfg = HOSTS[host]
        if host_cfg["expiry"] is not None and expiry_time not in host_cfg["expiry"]:
            return f"不支持的过期时间 '{expiry_time}'"
        return True

    def tensor_to_pil(self, image_tensor):
        img = image_tensor[0].cpu().numpy()
        img = (img * 255).astype(np.uint8)
        return Image.fromarray(img)

    def _encode_image(self, image, image_format):
        pil_image = self.tensor_to_pil(image)
        buf = io.BytesIO()
        save_format = image_format if image_format != "jpg" else "jpeg"
        if save_format == "gif":
            pil_image.save(buf, format="GIF", save_all=True)
        elif save_format in ("jpg", "jpeg"):
            if pil_image.mode in ("RGBA", "P"):
                pil_image = pil_image.convert("RGB")
            pil_image.save(buf, format="JPEG", quality=95)
        elif save_format == "webp":
            pil_image.save(buf, format="WEBP", quality=95)
        else:
            pil_image.save(buf, format=save_format.upper())
        return buf.getvalue()

    def _upload_0x0(self, file_bytes, full_filename, expiry_hours):
        host_cfg = HOSTS["0x0.st"]
        try:
            data = {"expires": expiry_hours}
            files = {"file": (full_filename, file_bytes, "application/octet-stream")}

            print(f"[ImageUpload] POST {host_cfg['url']} file={full_filename} expires={expiry_hours} size={len(file_bytes)}")

            response = requests.post(host_cfg["url"], files=files, data=data, timeout=120)

            print(f"[ImageUpload] response status={response.status_code} body={response.text[:500]}")

            if response.status_code == 200:
                url = response.text.strip()
                if url.startswith("http"):
                    return True, url
                else:
                    return False, f"0x0.st 返回异常内容：{url[:200]}"
            else:
                return False, f"0x0.st 请求失败 HTTP {response.status_code}：{response.text[:300]}"

        except requests.exceptions.Timeout:
            return False, "请求 0x0.st 超时"
        except requests.exceptions.ConnectionError:
            return False, "无法连接 0x0.st"
        except Exception as e:
            return False, f"上传 0x0.st 错误：{e}"

    def _upload_uguu(self, file_bytes, full_filename):
        host_cfg = HOSTS["uguu.se"]
        try:
            files = {"files[]": (full_filename, file_bytes, "application/octet-stream")}

            print(f"[ImageUpload] POST {host_cfg['url']} file={full_filename} size={len(file_bytes)}")

            response = requests.post(host_cfg["url"], files=files, timeout=120)

            print(f"[ImageUpload] response status={response.status_code} body={response.text[:500]}")

            if response.status_code == 200:
                try:
                    data = response.json()
                    url = data.get("files", [{}])[0].get("url", "") if data.get("files") else data.get("url", "")
                    if not url and data.get("success"):
                        files_list = data.get("files", [])
                        if files_list:
                            url = files_list[0].get("url", "")
                    if url and url.startswith("http"):
                        return True, url
                    return False, f"uguu.se JSON 中未找到 URL：{response.text[:300]}"
                except (json.JSONDecodeError, KeyError, IndexError) as e:
                    text = response.text.strip()
                    if text.startswith("http"):
                        return True, text
                    return False, f"uguu.se 返回非JSON：{text[:300]}"
            else:
                return False, f"uguu.se 请求失败 HTTP {response.status_code}：{response.text[:300]}"

        except requests.exceptions.Timeout:
            return False, "请求 uguu.se 超时"
        except requests.exceptions.ConnectionError:
            return False, "无法连接 uguu.se"
        except Exception as e:
            return False, f"上传 uguu.se 错误：{e}"

    def _upload_litterbox(self, file_bytes, full_filename, expiry_time):
        host_cfg = HOSTS["litterbox.catbox.moe"]
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
            "Accept": "*/*",
            "Origin": "https://litterbox.catbox.moe",
            "Referer": "https://litterbox.catbox.moe/",
        }

        try:
            print(f"[ImageUpload] POST {host_cfg['url']} file={full_filename} time={expiry_time} size={len(file_bytes)}")

            response = requests.post(
                host_cfg["url"],
                files={"fileToUpload": (full_filename, file_bytes, "application/octet-stream")},
                data={"reqtype": "fileupload", "time": expiry_time},
                headers=headers,
                timeout=120,
            )

            print(f"[ImageUpload] response status={response.status_code} body={response.text[:500]}")

            if response.status_code == 500:
                print("[ImageUpload] HTTP 500, retrying with urllib...")
                retry = self._upload_litterbox_urllib(file_bytes, full_filename, expiry_time, headers)
                if retry is not None:
                    return retry

            if response.status_code == 200:
                url = response.text.strip()
                if url.startswith("http"):
                    return True, url
                else:
                    return False, f"litterbox 返回异常内容：{url[:200]}"
            else:
                return False, f"litterbox 请求失败 HTTP {response.status_code}：{response.text[:300]}"

        except requests.exceptions.Timeout:
            return False, "请求 litterbox 超时"
        except requests.exceptions.ConnectionError:
            return False, "无法连接 litterbox"
        except Exception as e:
            return False, f"上传 litterbox 错误：{e}"

    def _upload_litterbox_urllib(self, file_bytes, full_filename, expiry_time, headers):
        import uuid
        host_cfg = HOSTS["litterbox.catbox.moe"]
        boundary = uuid.uuid4().hex

        body = b''
        for name, value in [("reqtype", "fileupload"), ("time", expiry_time)]:
            body += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()

        body += f'--{boundary}\r\nContent-Disposition: form-data; name="fileToUpload"; filename="{full_filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
        body += file_bytes
        body += f'\r\n--{boundary}--\r\n'.encode()

        print(f"[ImageUpload] urllib retry boundary={boundary[:16]}... len={len(body)}")

        try:
            req = urllib.request.Request(
                host_cfg["url"], data=body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}", **headers},
            )
            resp = urllib.request.urlopen(req, timeout=120)
            resp_data = resp.read().decode("utf-8").strip()
            print(f"[ImageUpload] urllib response status={resp.status} body={resp_data[:500]}")
            if resp.status == 200 and resp_data.startswith("http"):
                return True, resp_data
            elif resp.status == 200:
                return False, f"litterbox(urllib) 返回异常内容：{resp_data[:200]}"
            return False, f"litterbox(urllib) HTTP {resp.status}"
        except urllib.error.HTTPError as e:
            err = e.read().decode("utf-8", errors="replace")[:300]
            print(f"[ImageUpload] urllib HTTPError {e.code}: {err}")
            return False, f"litterbox(urllib) HTTP {e.code}"
        except Exception as e:
            print(f"[ImageUpload] urllib exception: {e}")
            return None

    def _do_upload(self, host, file_bytes, full_filename, expiry_time):
        host_cfg = HOSTS[host]
        expiry_val = host_cfg["expiry"].get(expiry_time, expiry_time) if host_cfg["expiry"] else expiry_time
        if host == "0x0.st":
            return self._upload_0x0(file_bytes, full_filename, expiry_val)
        elif host == "uguu.se":
            return self._upload_uguu(file_bytes, full_filename)
        else:
            return self._upload_litterbox(file_bytes, full_filename, expiry_val)

    def upload(self, image, host, file_name, image_format, expiry_time, retry, fallback_host, enable_upload):
        if not enable_upload:
            return ("", "上传功能已禁用", False)

        ext = "jpg" if image_format == "jpeg" else image_format
        full_filename = f"{file_name}.{ext}"

        try:
            file_bytes = self._encode_image(image, image_format)
        except Exception as e:
            return ("", f"编码图片失败：{e}", False)

        attempt_hosts = [host]
        if fallback_host != "None" and fallback_host != host:
            attempt_hosts.append(fallback_host)

        for current_host in attempt_hosts:
            current_expiry = expiry_time
            current_cfg = HOSTS[current_host]
            if current_cfg["expiry"] is None:
                pass
            elif expiry_time not in current_cfg["expiry"]:
                closest = list(current_cfg["expiry"].keys())[0]
                current_expiry = closest
                print(f"[ImageUpload] {current_host} 不支持 {expiry_time}，使用 {closest}")

            for attempt in range(1, retry + 2):
                print(f"[ImageUpload] 尝试 {current_host} (第{attempt}次)")
                ok, result = self._do_upload(current_host, file_bytes, full_filename, current_expiry)
                if ok:
                    expiry_info = f"，过期时间 {current_expiry}" if current_cfg["expiry"] is not None else ""
                    return (result, f"上传成功({current_host}){expiry_info}", True)
                print(f"[ImageUpload] {current_host} 第{attempt}次失败：{result}")
                if attempt <= retry:
                    print(f"[ImageUpload] {RETRY_DELAY}秒后重试...")
                    time.sleep(RETRY_DELAY)

        expiry_info = f"，过期时间 {expiry_time}" if HOSTS[host]["expiry"] is not None else ""
        return ("", f"所有尝试均失败({', '.join(attempt_hosts)})", False)


class LoadImageDelete:

    @classmethod
    def INPUT_TYPES(s):
        input_dir = folder_paths.get_input_directory()
        files = [f for f in os.listdir(input_dir) if os.path.isfile(os.path.join(input_dir, f))]
        return {
            "required": {
                "image": (sorted(files), {"image_upload": True})
            }
        }

    CATEGORY = "ABC/image"
    RETURN_TYPES = ("IMAGE", "MASK")
    RETURN_NAMES = ("image", "mask")
    FUNCTION = "load_image"
    DESCRIPTION = "加载图像并在加载完成后自动删除源文件"

    def load_image(self, image):
        image_path = folder_paths.get_annotated_filepath(image)

        img = Image.open(image_path)
        output_images = []
        output_masks = []

        for i in ImageSequence.Iterator(img):
            i = ImageOps.exif_transpose(i)
            if i.mode == 'I':
                i = i.point(lambda i: i * (1 / 255))
            image_pil = i.convert("RGB")
            image_np = np.array(image_pil).astype(np.float32) / 255.0
            image_tensor = torch.from_numpy(image_np)[None,]

            if 'A' in i.getbands():
                mask = np.array(i.getchannel('A')).astype(np.float32) / 255.0
                mask = 1.0 - torch.from_numpy(mask)
            else:
                mask = torch.zeros((64, 64), dtype=torch.float32, device="cpu")

            output_images.append(image_tensor)
            output_masks.append(mask.unsqueeze(0))

        if len(output_images) > 1:
            output_image = torch.cat(output_images, dim=0)
            output_mask = torch.cat(output_masks, dim=0)
        else:
            output_image = output_images[0]
            output_mask = output_masks[0]

        try:
            if os.path.exists(image_path):
                os.remove(image_path)
                print(f"[LoadImageDelete] Deleted source image: {image_path}")
        except Exception as e:
            print(f"[LoadImageDelete] Warning: Failed to delete {image_path}: {e}")

        return (output_image, output_mask)

    @classmethod
    def IS_CHANGED(s, image):
        image_path = folder_paths.get_annotated_filepath(image)
        if not os.path.exists(image_path):
            return float("nan")
        m = hashlib.sha256()
        with open(image_path, "rb") as f:
            m.update(f.read())
        return m.digest().hex()

    @classmethod
    def VALIDATE_INPUTS(s, image):
        if not folder_paths.exists_annotated_filepath(image):
            return "Image file not found. It may have been deleted after the previous run. Please re-upload the image."
        return True


class YAMLStringToJson:

    @classmethod
    def INPUT_TYPES(s):
        return {
            "required": {
                "yaml_string": ("STRING", {
                    "multiline": True,
                    "default": "",
                    "placeholder": "在此粘贴 YAML 内容...",
                }),
                "indent": ("INT", {
                    "default": 2,
                    "min": 0,
                    "max": 10,
                    "step": 1,
                    "display": "number"
                }),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("json_string",)
    FUNCTION = "convert"
    CATEGORY = "ABC/utils"
    DESCRIPTION = "将 YAML 字符串转换为 JSON 字符串"

    def convert(self, yaml_string, indent):
        try:
            data = yaml.safe_load(yaml_string)
            json_str = json.dumps(data, indent=indent, ensure_ascii=False, default=str)
            return (json_str,)
        except yaml.YAMLError as e:
            raise RuntimeError(f"YAML 解析错误: {e}")
        except Exception as e:
            raise RuntimeError(f"转换错误: {e}")


SHORTEN_HOSTS = {
    "1pt.co": {
        "endpoint": "https://thakkaha.dev.fast.sheridanc.on.ca/1pt/addURL.php",
    },
    "urlfy.org": {
        "endpoint": "https://www.urlfy.org/api/v1/shorten",
    },
}

FALLBACK_HOSTS_HOST = ["None"] + list(HOSTS.keys())
FALLBACK_HOSTS_SHORTEN = ["None"] + list(SHORTEN_HOSTS.keys())


class ShortenURL:

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "long_url": ("STRING", {
                    "multiline": False,
                    "default": "",
                    "placeholder": "https://example.com/very/long/url",
                }),
                "host": (list(SHORTEN_HOSTS.keys()), {"default": "1pt.co"}),
                "custom_short": ("STRING", {
                    "multiline": False,
                    "default": "",
                    "placeholder": "留空则自动生成短链后缀",
                }),
                "retry": ("INT", {
                    "default": 2,
                    "min": 0,
                    "max": 5,
                    "step": 1,
                }),
                "fallback_host": (FALLBACK_HOSTS_SHORTEN, {"default": "None"}),
                "enable": ("BOOLEAN", {
                    "default": True,
                    "label_on": "生成",
                    "label_off": "禁用",
                }),
            },
        }

    RETURN_TYPES = ("STRING", "STRING", "BOOLEAN")
    RETURN_NAMES = ("short_url", "status", "success")
    FUNCTION = "shorten"
    CATEGORY = "ABC/utils"
    DESCRIPTION = "将长 URL 缩短为短链（支持重试和回退）"

    def _shorten_1pt(self, long_url, custom_short):
        host_cfg = SHORTEN_HOSTS["1pt.co"]
        try:
            params = {"url": long_url}
            if custom_short and custom_short.strip():
                cleaned = custom_short.strip().removeprefix("1pt.co/")
                params["cu"] = cleaned

            print(f"[ShortenURL] GET {host_cfg['endpoint']} params={params}")

            response = requests.get(host_cfg["endpoint"], params=params, timeout=30)

            print(f"[ShortenURL] response status={response.status_code} body={response.text[:500]}")

            if response.status_code in (200, 201):
                try:
                    data = response.json()
                    short_path = data.get("short", "")
                    if short_path:
                        return True, f"https://1pt.co/{short_path}"
                    return False, f"1pt.co JSON 中无 short 字段：{response.text[:300]}"
                except json.JSONDecodeError:
                    return False, f"1pt.co 返回非JSON：{response.text[:300]}"
            else:
                return False, f"1pt.co 请求失败 HTTP {response.status_code}：{response.text[:300]}"

        except requests.exceptions.Timeout:
            return False, "请求 1pt.co 超时"
        except requests.exceptions.ConnectionError:
            return False, "无法连接 1pt.co"
        except Exception as e:
            return False, f"短链生成错误：{e}"

    def _shorten_urlfy(self, long_url):
        host_cfg = SHORTEN_HOSTS["urlfy.org"]
        try:
            print(f"[ShortenURL] POST {host_cfg['endpoint']} url={long_url}")

            response = requests.post(host_cfg["endpoint"], json={"url": long_url}, timeout=30)

            print(f"[ShortenURL] response status={response.status_code} body={response.text[:500]}")

            if response.status_code in (200, 201):
                try:
                    data = response.json()
                    short_url = data.get("shortUrl", data.get("short_url", ""))
                    if short_url and short_url.startswith("http"):
                        return True, short_url
                    return False, f"urlfy.org JSON 中无 shortUrl：{response.text[:300]}"
                except json.JSONDecodeError:
                    return False, f"urlfy.org 返回非JSON：{response.text[:300]}"
            else:
                return False, f"urlfy.org 请求失败 HTTP {response.status_code}：{response.text[:300]}"

        except requests.exceptions.Timeout:
            return False, "请求 urlfy.org 超时"
        except requests.exceptions.ConnectionError:
            return False, "无法连接 urlfy.org"
        except Exception as e:
            return False, f"urlfy.org 短链生成错误：{e}"

    def _do_shorten(self, host, long_url, custom_short):
        if host == "1pt.co":
            return self._shorten_1pt(long_url, custom_short)
        elif host == "urlfy.org":
            return self._shorten_urlfy(long_url)
        return False, f"未实现的短链服务：{host}"

    def shorten(self, long_url, host, custom_short, retry, fallback_host, enable):
        if not enable:
            return ("", "短链生成已禁用", False)

        if not long_url or not long_url.strip():
            return ("", "长 URL 不能为空", False)

        long_url = long_url.strip()
        if not long_url.startswith(("http://", "https://")):
            long_url = "https://" + long_url

        attempt_hosts = [host]
        if fallback_host != "None" and fallback_host != host:
            attempt_hosts.append(fallback_host)

        for current_host in attempt_hosts:
            for attempt in range(1, retry + 2):
                print(f"[ShortenURL] 尝试 {current_host} (第{attempt}次)")
                ok, result = self._do_shorten(current_host, long_url, custom_short)
                if ok:
                    return (result, f"短链生成成功({current_host})", True)
                print(f"[ShortenURL] {current_host} 第{attempt}次失败：{result}")
                if attempt <= retry:
                    print(f"[ShortenURL] {RETRY_DELAY}秒后重试...")
                    time.sleep(RETRY_DELAY)

        return ("", f"所有尝试均失败({', '.join(attempt_hosts)})", False)





class ImageTransformPIL:

    INTERPOLATION_MAP = {
        "nearest": Image.Resampling.NEAREST,
        "bilinear": Image.Resampling.BILINEAR,
        "bicubic": Image.Resampling.BICUBIC,
        "lanczos": Image.Resampling.LANCZOS,
    }

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "image": ("IMAGE",),
                "mode": (
                    ["none", "rotate", "resize", "flip_h", "flip_v", "shear", "perspective"],
                    {"default": "none"},
                ),
                "angle": ("FLOAT", {
                    "default": 0.0,
                    "min": -360.0,
                    "max": 360.0,
                    "step": 0.5,
                }),
                "resize_width": ("INT", {
                    "default": 512,
                    "min": 1,
                    "max": 16384,
                    "step": 1,
                }),
                "resize_height": ("INT", {
                    "default": 512,
                    "min": 1,
                    "max": 16384,
                    "step": 1,
                }),
                "keep_aspect_ratio": ("BOOLEAN", {
                    "default": False,
                    "label_on": "保持比例",
                    "label_off": "自由缩放",
                }),
                "shear_x": ("FLOAT", {
                    "default": 0.0,
                    "min": -1.0,
                    "max": 1.0,
                    "step": 0.01,
                }),
                "shear_y": ("FLOAT", {
                    "default": 0.0,
                    "min": -1.0,
                    "max": 1.0,
                    "step": 0.01,
                }),
                "perspective_tl": ("STRING", {
                    "default": "0,0",
                    "multiline": False,
                }),
                "perspective_tr": ("STRING", {
                    "default": "1,0",
                    "multiline": False,
                }),
                "perspective_br": ("STRING", {
                    "default": "1,1",
                    "multiline": False,
                }),
                "perspective_bl": ("STRING", {
                    "default": "0,1",
                    "multiline": False,
                }),
                "interpolation": (
                    list(cls.INTERPOLATION_MAP.keys()),
                    {"default": "bicubic"},
                ),
                "fill_color": ("STRING", {
                    "default": "#000000",
                    "multiline": False,
                }),
                "perspective_fit": (
                    ["original", "expand", "fit"],
                    {"default": "original"},
                ),
            },
        }

    RETURN_TYPES = ("IMAGE", "MASK")
    RETURN_NAMES = ("image", "mask")
    FUNCTION = "transform"
    CATEGORY = "ABC/image"
    DESCRIPTION = "使用 Pillow 对图像进行旋转、缩放、翻转、剪切、透视变换"

    def _parse_color(self, color_str):
        hex_color = color_str.strip()
        if hex_color.startswith("#"):
            hex_color = hex_color[1:]
        if len(hex_color) == 8:
            r = int(hex_color[0:2], 16)
            g = int(hex_color[2:4], 16)
            b = int(hex_color[4:6], 16)
            a = int(hex_color[6:8], 16)
            return (r, g, b, a)
        if len(hex_color) == 6:
            return tuple(int(hex_color[i:i+2], 16) for i in (0, 2, 4)) + (255,)
        return (0, 0, 0, 255)

    def _parse_point(self, point_str):
        parts = point_str.strip().split(",")
        vals = [float(p.strip()) for p in parts]
        if len(vals) != 2:
            return (0.0, 0.0)
        return (vals[0], vals[1])

    @staticmethod
    def _compute_perspective_coeffs(from_pts, to_pts):
        # Compute PIL PERSPECTIVE coefficients mapping from_pts -> to_pts
        # from_pts[i] in output → to_pts[i] in source
        # Result: for output (x,y), source = (a*x+b*y+c)/(g*x+h*y+1), (d*x+e*y+f)/(g*x+h*y+1)
        matrix = []
        rhs = []
        for (x, y), (u, v) in zip(from_pts, to_pts):
            matrix.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
            rhs.append(u)
            matrix.append([0, 0, 0, x, y, 1, -v * x, -v * y])
            rhs.append(v)
        M = np.array(matrix, dtype=np.float64)
        B = np.array(rhs, dtype=np.float64)
        coeffs = np.linalg.solve(M, B)
        return tuple(coeffs.tolist())

    def transform(self, image, mode, angle, resize_width, resize_height,
                  keep_aspect_ratio, shear_x, shear_y,
                  perspective_tl, perspective_tr, perspective_br, perspective_bl,
                  interpolation, fill_color, perspective_fit):
        img = image[0].cpu().numpy()
        img = (img * 255).astype(np.uint8)
        pil_img = Image.fromarray(img).convert("RGBA")

        resample = self.INTERPOLATION_MAP.get(interpolation, Image.Resampling.BICUBIC)
        bg_color = self._parse_color(fill_color)

        if mode == "none":
            pass

        elif mode == "rotate":
            if angle != 0:
                pil_img = pil_img.rotate(angle, resample=resample, expand=True, fillcolor=bg_color)

        elif mode == "resize":
            if keep_aspect_ratio:
                orig_w, orig_h = pil_img.size
                ratio = min(resize_width / orig_w, resize_height / orig_h)
                new_w = max(1, int(orig_w * ratio))
                new_h = max(1, int(orig_h * ratio))
                pil_img = pil_img.resize((new_w, new_h), resample=resample)
            else:
                pil_img = pil_img.resize((resize_width, resize_height), resample=resample)

        elif mode == "flip_h":
            pil_img = pil_img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)

        elif mode == "flip_v":
            pil_img = pil_img.transpose(Image.Transpose.FLIP_TOP_BOTTOM)

        elif mode == "shear":
            if shear_x != 0 or shear_y != 0:
                orig_size = pil_img.size
                pil_img = pil_img.transform(
                    orig_size, Image.Transform.AFFINE,
                    (1, shear_x, 0, shear_y, 1, 0),
                    resample=resample, fillcolor=bg_color,
                )

        elif mode == "perspective":
            w, h = pil_img.size
            tl = self._parse_point(perspective_tl)
            tr = self._parse_point(perspective_tr)
            br = self._parse_point(perspective_br)
            bl = self._parse_point(perspective_bl)

            from_pts = [
                (tl[0] * w, tl[1] * h),
                (tr[0] * w, tr[1] * h),
                (br[0] * w, br[1] * h),
                (bl[0] * w, bl[1] * h),
            ]
            to_pts = [(0.0, 0.0), (float(w), 0.0), (float(w), float(h)), (0.0, float(h))]

            if perspective_fit == "expand" or perspective_fit == "fit":
                xs = [p[0] for p in from_pts]
                ys = [p[1] for p in from_pts]
                min_x = min(min(xs), 0.0)
                min_y = min(min(ys), 0.0)
                max_x = max(max(xs), float(w))
                max_y = max(max(ys), float(h))

                if perspective_fit == "fit":
                    bbox_w = max_x - min_x
                    bbox_h = max_y - min_y
                    scale = min(w / bbox_w, h / bbox_h) if bbox_w > 0 and bbox_h > 0 else 1.0
                    center_x = (min_x + max_x) / 2.0
                    center_y = (min_y + max_y) / 2.0
                    from_pts = [
                        ((p[0] - center_x) * scale + w / 2.0,
                         (p[1] - center_y) * scale + h / 2.0)
                        for p in from_pts
                    ]
                    out_size = (w, h)
                    coeffs = self._compute_perspective_coeffs(from_pts, to_pts)
                    pil_img = pil_img.transform(
                        out_size, Image.Transform.PERSPECTIVE, coeffs,
                        resample=resample, fillcolor=bg_color,
                    )
                else:
                    new_w = int(math.ceil(max_x - min_x))
                    new_h = int(math.ceil(max_y - min_y))
                    shifted_from_pts = [(p[0] - min_x, p[1] - min_y) for p in from_pts]
                    shifted_to_pts = [(0.0, 0.0), (float(w), 0.0), (float(w), float(h)), (0.0, float(h))]
                    coeffs = self._compute_perspective_coeffs(shifted_from_pts, shifted_to_pts)
                    out_size = (max(new_w, 1), max(new_h, 1))
                    pil_img = pil_img.transform(
                        out_size, Image.Transform.PERSPECTIVE, coeffs,
                        resample=resample, fillcolor=bg_color,
                    )
            else:
                coeffs = self._compute_perspective_coeffs(from_pts, to_pts)
                pil_img = pil_img.transform(
                    pil_img.size, Image.Transform.PERSPECTIVE, coeffs,
                    resample=resample, fillcolor=bg_color,
                )

        result = pil_img.convert("RGBA")
        r, g, b, a = result.split()
        result_rgb = Image.merge("RGB", (r, g, b))
        result_np = np.array(result_rgb).astype(np.float32) / 255.0
        mask_np = np.array(a).astype(np.float32) / 255.0
        mask_tensor = 1.0 - torch.from_numpy(mask_np)[None, :, :]
        result_tensor = torch.from_numpy(result_np)[None,]
        return (result_tensor, mask_tensor)


class SaveImageWebP:
    def __init__(self):
        self.output_dir = folder_paths.get_output_directory()
        self.type = "output"
        self.prefix_append = ""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "images": ("IMAGE",),
                "filename_prefix": ("STRING", {
                    "default": "ABC/WebP",
                    "multiline": False,
                }),
                "quality": ("INT", {
                    "default": 90,
                    "min": 1,
                    "max": 100,
                    "step": 1,
                }),
                "lossless": ("BOOLEAN", {
                    "default": False,
                    "label_on": "无损",
                    "label_off": "有损",
                }),
                "method": ("INT", {
                    "default": 4,
                    "min": 0,
                    "max": 6,
                    "step": 1,
                }),
            },
            "hidden": {
                "prompt": "PROMPT", "extra_pnginfo": "EXTRA_PNGINFO"
            },
        }

    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("images",)
    FUNCTION = "save_images"
    OUTPUT_NODE = True
    CATEGORY = "ABC/image"
    DESCRIPTION = "将图像保存为 WebP 格式（预览亦为 WebP）"

    def _create_webp_metadata(self, pil_image, prompt, extra_pnginfo):
        """Creates EXIF metadata bytes for WebP images."""
        exif_data = pil_image.getexif()
        if args.disable_metadata:
            return exif_data
        if prompt is not None:
            exif_data[0x0110] = "prompt:{}".format(json.dumps(prompt))  # EXIF 0x0110 = Model
        if extra_pnginfo is not None:
            inital_exif_tag = 0x010F  # EXIF 0x010f = Make
            for key, value in extra_pnginfo.items():
                exif_data[inital_exif_tag] = "{}:{}".format(key, json.dumps(value))
                inital_exif_tag -= 1
        return exif_data

    def save_images(self, images, filename_prefix="ABC/WebP", quality=90, lossless=False, method=4, prompt=None, extra_pnginfo=None):
        filename_prefix += self.prefix_append
        full_output_folder, filename, counter, subfolder, filename_prefix = folder_paths.get_save_image_path(
            filename_prefix, self.output_dir, images[0].shape[1], images[0].shape[0]
        )
        results = list()
        for (batch_number, image) in enumerate(images):
            i = 255. * image.cpu().numpy()
            img = Image.fromarray(np.clip(i, 0, 255).astype(np.uint8))
            exif_data = self._create_webp_metadata(img, prompt, extra_pnginfo)

            filename_with_batch_num = filename.replace("%batch_num%", str(batch_number))
            file = f"{filename_with_batch_num}_{counter:05}_.webp"
            img.save(
                os.path.join(full_output_folder, file),
                exif=exif_data,
                quality=quality,
                lossless=lossless,
                method=method,
            )
            print(f"[SaveImageWebP] saved {file} quality={quality} lossless={lossless} method={method}")
            results.append({
                "filename": file,
                "subfolder": subfolder,
                "type": self.type
            })
            counter += 1

        return {"ui": {"images": results}, "result": (images,)}


class PreviewImageWebP(SaveImageWebP):
    def __init__(self):
        super().__init__()
        self.output_dir = folder_paths.get_temp_directory()
        self.type = "temp"
        self.prefix_append = "_temp_" + ''.join(random.choice("abcdefghijklmnopqrstupvxyz") for x in range(5))

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "images": ("IMAGE",),
            },
        }

    CATEGORY = "ABC/image"
    DESCRIPTION = "以 WebP 格式预览图像（临时文件，不保存到输出目录）"

    def save_images(self, images):
        return super().save_images(
            images,
            filename_prefix="preview",
            quality=90,
            lossless=False,
            method=4,
        )


def _natural_sort_key(name):
    """Natural sort: file2 < file10, case-insensitive."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r'(\d+)', name)]


def _normalize_extensions(ext_str):
    """' png, .JPG, webp ' -> {'png', 'jpg', 'webp'}"""
    exts = set()
    for part in (ext_str or "").split(","):
        part = part.strip().lower().lstrip(".")
        if part:
            exts.add(part)
    return exts


class ListFolderFiles:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "folder_path": ("STRING", {
                    "default": "",
                    "multiline": False,
                    "placeholder": "文件夹路径（绝对或相对）",
                }),
                "mode": ("BOOLEAN", {
                    "default": True,
                    "label_on": "选择",
                    "label_off": "排除",
                }),
                "extensions": ("STRING", {
                    "default": "",
                    "multiline": False,
                    "placeholder": "png, jpg, webp（逗号分隔）",
                }),
                "index": ("INT", {
                    "default": 0,
                    "min": 0,
                    "step": 1,
                }),
            },
        }

    RETURN_TYPES = ("STRING", "STRING", "STRING", "INT")
    RETURN_NAMES = ("file_path", "file_name", "file_stem", "index")
    FUNCTION = "list_files"
    CATEGORY = "ABC/file"
    DESCRIPTION = "遍历文件夹下的文件，按文件名排序，按索引选择（支持选择/排除后缀模式）"

    def list_files(self, folder_path, mode, extensions, index):
        if not folder_path or not folder_path.strip():
            raise RuntimeError("文件夹路径不能为空")

        folder_path = folder_path.strip()
        if not os.path.isabs(folder_path):
            folder_path = os.path.join(os.getcwd(), folder_path)
        folder_path = os.path.abspath(folder_path)

        if not os.path.isdir(folder_path):
            raise RuntimeError(f"目录不存在: {folder_path}")

        files = [f for f in os.listdir(folder_path) if os.path.isfile(os.path.join(folder_path, f))]
        files.sort(key=_natural_sort_key)

        exts = _normalize_extensions(extensions)
        if exts:
            if mode:
                files = [f for f in files if os.path.splitext(f)[1].lstrip(".").lower() in exts]
            else:
                files = [f for f in files if os.path.splitext(f)[1].lstrip(".").lower() not in exts]

        print(f"[ListFolderFiles] dir={folder_path} mode={'select' if mode else 'exclude'} exts={sorted(exts)} total={len(files)}")

        if index >= len(files):
            return ("", "", "", index)

        name = files[index]
        stem = os.path.splitext(name)[0]
        return (os.path.join(folder_path, name), name, stem, index)


IMAGE_FILE_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif", "bmp", "tif", "tiff"}


class LoadFileFromPath:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "file_path": ("STRING", {
                    "default": "",
                    "multiline": False,
                    "placeholder": "文件绝对或相对路径",
                }),
            },
        }

    RETURN_TYPES = ("*",)
    RETURN_NAMES = ("content",)
    FUNCTION = "load_file"
    CATEGORY = "ABC/file"
    DESCRIPTION = "按路径读取文件：图像文件输出 IMAGE，文本文件输出字符串"

    def _resolve_path(self, file_path):
        if not file_path or not file_path.strip():
            raise RuntimeError("文件路径不能为空")
        file_path = file_path.strip()

        if os.path.isabs(file_path):
            if os.path.exists(file_path):
                return file_path
            raise RuntimeError(f"文件不存在: {file_path}")

        candidates = [
            os.path.join(os.getcwd(), file_path),
            os.path.join(folder_paths.get_input_directory(), file_path),
        ]
        for candidate in candidates:
            if os.path.exists(candidate):
                return os.path.abspath(candidate)
        raise RuntimeError(f"文件不存在（已尝试: {', '.join(candidates)}）")

    def _load_image(self, path):
        img = Image.open(path)
        output_images = []
        for i in ImageSequence.Iterator(img):
            i = ImageOps.exif_transpose(i)
            if i.mode == 'I':
                i = i.point(lambda i: i * (1 / 255))
            image_pil = i.convert("RGB")
            image_np = np.array(image_pil).astype(np.float32) / 255.0
            output_images.append(torch.from_numpy(image_np)[None,])
        img.close()

        if len(output_images) > 1:
            output_image = torch.cat(output_images, dim=0)
        else:
            output_image = output_images[0]

        print(f"[LoadFileFromPath] image {path} shape={tuple(output_image.shape)}")
        return (output_image,)

    def _load_text(self, path):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
        print(f"[LoadFileFromPath] text {path} chars={len(text)}")
        return (text,)

    def load_file(self, file_path):
        path = self._resolve_path(file_path)
        ext = os.path.splitext(path)[1].lstrip(".").lower()
        if ext in IMAGE_FILE_EXTENSIONS:
            return self._load_image(path)
        return self._load_text(path)


class LoadFolderTxtFiles:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "folder_path": ("STRING", {
                    "default": "",
                    "multiline": False,
                    "placeholder": "文件夹路径（绝对或相对）",
                }),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("text",)
    FUNCTION = "load_folder"
    CATEGORY = "ABC/file"
    DESCRIPTION = "读取文件夹下所有 .txt 文件（非递归），按文件名自然排序，用换行合并为一个字符串"

    @staticmethod
    def _resolve_folder(folder_path):
        if not folder_path or not folder_path.strip():
            raise RuntimeError("文件夹路径不能为空")
        folder_path = folder_path.strip()

        if os.path.isabs(folder_path):
            candidates = [folder_path]
        else:
            candidates = [
                os.path.join(os.getcwd(), folder_path),
                os.path.join(folder_paths.get_input_directory(), folder_path),
            ]

        for candidate in candidates:
            if os.path.isdir(candidate):
                return os.path.abspath(candidate)
        raise RuntimeError(f"目录不存在（已尝试: {', '.join(candidates)}）")

    def load_folder(self, folder_path):
        folder = self._resolve_folder(folder_path)
        names = [
            name for name in os.listdir(folder)
            if name.lower().endswith(".txt") and os.path.isfile(os.path.join(folder, name))
        ]
        names.sort(key=_natural_sort_key)

        parts = []
        for name in names:
            path = os.path.join(folder, name)
            with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
                content = f.read()
            content = content.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
            print(f"[LoadFolderTxtFiles] {path} chars={len(content)}")
            if content:
                parts.append(content)

        if not names:
            print(f"[LoadFolderTxtFiles] 警告: 目录中没有 .txt 文件: {folder}")

        merged = "\n".join(parts)
        print(f"[LoadFolderTxtFiles] dir={folder} files={len(names)} chars={len(merged)}")
        return (merged,)

    @classmethod
    def IS_CHANGED(cls, folder_path):
        try:
            folder = cls._resolve_folder(folder_path)
        except Exception:
            return float("nan")

        digest = hashlib.sha256()
        for name in sorted(os.listdir(folder), key=_natural_sort_key):
            path = os.path.join(folder, name)
            if not (name.lower().endswith(".txt") and os.path.isfile(path)):
                continue
            stat = os.stat(path)
            digest.update(name.encode("utf-8", "replace"))
            digest.update(str(stat.st_mtime_ns).encode())
            digest.update(str(stat.st_size).encode())
        return digest.hexdigest()


WL_MARKER_ANY = re.compile(r"<wlr:[^<>]*>")
MAX_EXPAND_ROUNDS = 100
MAX_EXPAND_CHARS = 1024 * 1024


class TagDictReplace:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "dictionary": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "placeholder": "每行一个 键=值",
                }),
                "text": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "placeholder": "待替换文本",
                }),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("text",)
    FUNCTION = "replace"
    CATEGORY = "ABC/text"
    DESCRIPTION = "按 xxx=xxx 字典替换文本：最长键优先、任意位置匹配、迭代到无命中；<wlr:...> 内部不参与替换"

    @staticmethod
    def _parse_dictionary(dictionary):
        mapping = {}
        for line in dictionary.lstrip("\ufeff").splitlines():
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key:
                mapping[key] = value.strip()
        return mapping

    def replace(self, dictionary, text):
        mapping = self._parse_dictionary(dictionary or "")
        if not mapping or not text:
            return (text,)

        keys = sorted(mapping, key=len, reverse=True)
        seen = {text}
        current = text

        for round_index in range(1, MAX_EXPAND_ROUNDS + 1):
            out = []
            i = 0
            hit = False
            while i < len(current):
                marker = WL_MARKER_ANY.match(current, i)
                if marker:
                    out.append(marker.group(0))
                    i = marker.end()
                    continue
                for key in keys:
                    if current.startswith(key, i):
                        out.append(mapping[key])
                        i += len(key)
                        hit = True
                        break
                else:
                    out.append(current[i])
                    i += 1

            expanded = "".join(out)
            if not hit:
                break
            if len(expanded) > MAX_EXPAND_CHARS:
                print(f"[TagDictReplace] 警告: 展开结果超过 {MAX_EXPAND_CHARS} 字符，停止于第 {round_index} 轮")
                current = expanded
                break
            if expanded in seen:
                print(f"[TagDictReplace] 警告: 检测到循环展开，停止于第 {round_index} 轮")
                current = expanded
                break

            seen.add(expanded)
            current = expanded
        else:
            print(f"[TagDictReplace] 警告: 达到最大展开轮数 {MAX_EXPAND_ROUNDS}，停止")

        print(f"[TagDictReplace] keys={len(keys)} in={len(text)} out={len(current)}")
        return (current,)


_STRING_CACHE = {}


class StringCache:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "optional": {
                "text": ("STRING", {"forceInput": True}),
            },
            "hidden": {
                "unique_id": "UNIQUE_ID",
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("text",)
    FUNCTION = "cache_string"
    OUTPUT_NODE = True
    CATEGORY = "ABC/text"
    DESCRIPTION = "字符串缓存节点：一个输入一个输出。输入非空时更新缓存并输出；输入为空或未连接时自动输出缓存。参考 PreviewAny 附带文本预览框展示当前缓存内容。"

    @classmethod
    def IS_CHANGED(cls, text=None, unique_id=None, **kwargs):
        return float("NaN")

    @classmethod
    def VALIDATE_INPUTS(cls, **kwargs):
        return True

    def cache_string(self, text=None, unique_id=None, string=None, **kwargs):
        if text is None and string is not None:
            text = string

        if isinstance(unique_id, (list, tuple)):
            unique_id = unique_id[0] if unique_id else None
        key = str(unique_id) if unique_id is not None else "default"

        if isinstance(text, (list, tuple)):
            text = "\n".join(str(item) for item in text if item is not None)

        is_empty = text is None or (isinstance(text, str) and text.strip() == "")
        if not is_empty:
            cached = str(text)
            _STRING_CACHE[key] = cached
        else:
            cached = _STRING_CACHE.get(key, "")

        return {"ui": {"text": (cached,)}, "result": (cached,)}


WLR_LORA_RX = re.compile(r"<wlr:([^:<>]*):([^:<>]*):([^:<>]*):([^:<>]*)>")
WLR_CLEAN_RX = re.compile(r"<wlr:[^<>]*>[ \t]*[,，]?[ \t]*")
LORA_EXT_RX = re.compile(r"\.(?:safetensors|ckpt|pt2|pt|bin|pth|pkl|sft)$", re.IGNORECASE)


def _normalize_lora_rel(rel):
    path = (rel or "").strip().replace("\\", "/")
    if not path:
        raise RuntimeError("LoRA 路径为空")
    path = LORA_EXT_RX.sub("", path)
    parts = [part for part in path.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise RuntimeError(f"非法 LoRA 路径: {rel!r}")
    return "/".join(parts)


def _build_lora_index():
    exact = {}
    folded = {}
    ambiguous = set()
    for name in folder_paths.get_filename_list("loras"):
        try:
            key = _normalize_lora_rel(name)
        except RuntimeError:
            print(f"[DynamicLoraWL] 跳过非法 LoRA 文件名: {name!r}")
            continue
        current = exact.get(key)
        if current is None or (
            not current.lower().endswith(".safetensors")
            and name.lower().endswith(".safetensors")
        ):
            exact[key] = name

        folded_key = key.casefold()
        if folded_key in ambiguous:
            continue
        previous = folded.get(folded_key)
        if previous is None:
            folded[folded_key] = name
        elif previous != name:
            ambiguous.add(folded_key)
            folded.pop(folded_key, None)
    return exact, folded, ambiguous


def _resolve_lora_path(rel, index):
    exact, folded, ambiguous = index
    key = _normalize_lora_rel(rel)

    name = exact.get(key)
    if name is None:
        folded_key = key.casefold()
        if folded_key in ambiguous:
            raise RuntimeError(f"LoRA 路径大小写不唯一，无法确定: {rel!r}")
        name = folded.get(folded_key)
        if name is None:
            raise RuntimeError(f"LoRA 未找到: {rel!r}（标准化为 {key!r}）")
        print(f"[DynamicLoraWL] 大小写匹配: {rel} -> {name}")

    return folder_paths.get_full_path_or_raise("loras", name)


def _assert_wlr_markers(text):
    pos = 0
    for match in WLR_LORA_RX.finditer(text):
        gap = text[pos:match.start()]
        if "<wlr:" in gap:
            bad = gap[gap.index("<wlr:"):]
            raise RuntimeError(f"无法解析的 LoRA 标记（应为 <wlr:路径:B:C:D>）: {bad[:80]!r}")
        pos = match.end()

    tail = text[pos:]
    if "<wlr:" in tail:
        bad = tail[tail.index("<wlr:"):]
        raise RuntimeError(f"无法解析的 LoRA 标记（应为 <wlr:路径:B:C:D>）: {bad[:80]!r}")


def _parse_lora_weight(raw, fallback):
    raw = raw.strip()
    if not raw:
        return fallback
    try:
        value = float(raw)
    except ValueError:
        raise RuntimeError(f"LoRA 权重不是数字: {raw!r}")
    if not math.isfinite(value):
        raise RuntimeError(f"LoRA 权重必须是有限数字: {raw!r}")
    return value


def _clean_lora_text(text):
    cleaned = WLR_CLEAN_RX.sub("", text)
    cleaned = re.sub(r"([,，])[ \t]*[,，]", r"\1", cleaned)
    cleaned = re.sub(r"[ \t]+([,，])", r"\1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip(" \t\r\n,，")


class DynamicLoraWL:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "model": ("MODEL",),
                "clip": ("CLIP",),
                "text": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "placeholder": "<wlr:Anima\\Chara\\...:1:1:1>",
                }),
            },
        }

    RETURN_TYPES = ("MODEL", "CLIP", "STRING")
    RETURN_NAMES = ("model", "clip", "clean_text")
    FUNCTION = "load_loras"
    CATEGORY = "ABC/lora"
    DESCRIPTION = "解析文本中的 <wlr:相对路径:B:C:D>，按顺序加载 LoRA（C=UNet、D=CLIP；C/D 为空或 1 时使用 B），并输出剔除标记后的干净文本"

    def load_loras(self, model, clip, text):
        text = text or ""
        _assert_wlr_markers(text)
        matches = list(WLR_LORA_RX.finditer(text))
        if not matches:
            return (model, clip, text)

        index = _build_lora_index()
        loaded = {}

        for match in matches:
            rel, b_raw, c_raw, d_raw = match.groups()
            path = _resolve_lora_path(rel, index)

            b = _parse_lora_weight(b_raw, 1.0)
            unet_weight = _parse_lora_weight(c_raw, b)
            clip_weight = _parse_lora_weight(d_raw, b)
            if unet_weight == 1.0:
                unet_weight = b
            if clip_weight == 1.0:
                clip_weight = b

            lora = loaded.get(path)
            if lora is None:
                lora = comfy.utils.load_torch_file(path, safe_load=True)
                loaded[path] = lora
                print(f"[DynamicLoraWL] loaded {path}")

            model, clip = comfy.sd.load_lora_for_models(
                model, clip, lora, unet_weight, clip_weight
            )
            print(f"[DynamicLoraWL] applied {rel} unet={unet_weight} clip={clip_weight}")

        return (model, clip, _clean_lora_text(text))


NODE_CLASS_MAPPINGS = {
    "ImageUpload": ImageUpload,
    "LoadImageDelete": LoadImageDelete,
    "YAMLStringToJson": YAMLStringToJson,
    "ShortenURL": ShortenURL,
    "ImageTransformPIL": ImageTransformPIL,
    "SaveImageWebP": SaveImageWebP,
    "PreviewImageWebP": PreviewImageWebP,
    "ListFolderFiles": ListFolderFiles,
    "LoadFileFromPath": LoadFileFromPath,
    "LoadFolderTxtFiles": LoadFolderTxtFiles,
    "TagDictReplace": TagDictReplace,
    "StringCache": StringCache,
    "DynamicLoraWL": DynamicLoraWL,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "ImageUpload": "Upload Image",
    "LoadImageDelete": "Load Image (Auto Delete)",
    "YAMLStringToJson": "YAML String To JSON",
    "ShortenURL": "Shorten URL",
    "ImageTransformPIL": "Image Transform (PIL)",
    "SaveImageWebP": "Save Image (WebP)",
    "PreviewImageWebP": "Preview Image (WebP)",
    "ListFolderFiles": "List Files From Folder",
    "LoadFileFromPath": "Load File From Path",
    "LoadFolderTxtFiles": "Load Folder TXT (Merge)",
    "TagDictReplace": "Tag Dictionary Replace",
    "StringCache": "String Cache",
    "DynamicLoraWL": "Dynamic LoRA (wlr)",
}