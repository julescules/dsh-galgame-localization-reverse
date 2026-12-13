label start:
    e "こんにちは、{name}。"
    "また会いましょう。"
    e happy "うれしい！" with dissolve
    menu:
        "はい":
            jump yes
        "いいえ" if can_refuse:
            jump no
    $ title = _("第一章")
    voice "v001.ogg"
    return
