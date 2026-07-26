"""证券代码格式转换。"""


def code_to_fund(code):
    """把 ``sh.600000`` 转为基本面表使用的 ``600000``。"""

    if "." in code:
        return code.split(".", 1)[1]
    return code

