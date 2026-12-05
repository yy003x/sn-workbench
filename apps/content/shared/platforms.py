"""内容渠道与媒体尺寸的单一事实源。"""

PLATFORM_SPEC = {
    "xiaohongshu": {"cover": (1080, 1080), "image": (1080, 1440), "max_images": 9},
    "moments": {"cover": (1080, 1080), "image": (1080, 1080), "max_images": 9},
    "wechat_group": {"cover": (1080, 1080), "image": (1080, 1080), "max_images": 9},
}
TEXT_PLATFORMS = (
    "xiaohongshu",
    "moments",
    "private_message",
    "wechat_group",
    "official_account",
)
MEDIA_PLATFORMS = tuple(PLATFORM_SPEC)
TEXT_PACKAGE_PLATFORMS = {"private_message", "official_account"}
