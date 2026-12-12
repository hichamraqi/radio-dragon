# -*- coding: utf-8 -*-
"""يدقّق صفوف الواجهة: أي self.X يُقرأ قبل أن يُكتب في __init__؟

الخطأ الذي وصل المستخدم ('RadioWindow' object has no attribute '_volume_attempt')
من هذا النوع: خاصية تُقرأ في معاودة، ولا تُهيَّأ إلا في مسار آخر.
"""

import ast
import sys

TARGET = sys.argv[1] if len(sys.argv) > 1 else "radio_dragon.py"


def class_init_assignments(cls):
    """الخصائص التي تُكتب داخل __init__ مباشرة (وليس داخل دالة داخلية)."""
    names = set()
    for node in cls.body:
        if isinstance(node, ast.FunctionDef) and node.name == "__init__":
            for stmt in ast.walk(node):
                if isinstance(stmt, ast.Assign):
                    for target in stmt.targets:
                        if (isinstance(target, ast.Attribute)
                                and isinstance(target.value, ast.Name)
                                and target.value.id == "self"):
                            names.add(target.attr)
                elif isinstance(stmt, ast.AnnAssign):
                    target = stmt.target
                    if (isinstance(target, ast.Attribute)
                            and isinstance(target.value, ast.Name)
                            and target.value.id == "self"):
                        names.add(target.attr)
    return names


def method_assignments(cls):
    """كل ما يُكتب في أي دالة، لتمييز 'غير مهيَّأ' من 'مهيَّأ في مكان آخر'."""
    names = {}
    for node in cls.body:
        if isinstance(node, ast.FunctionDef):
            for stmt in ast.walk(node):
                if isinstance(stmt, ast.Assign):
                    for target in stmt.targets:
                        if (isinstance(target, ast.Attribute)
                                and isinstance(target.value, ast.Name)
                                and target.value.id == "self"):
                            names.setdefault(target.attr, set()).add(node.name)
    return names


def main():
    source = open(TARGET, encoding="utf-8").read()
    tree = ast.parse(source)
    problems = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        in_init = class_init_assignments(node)
        anywhere = method_assignments(node)
        for attr, methods in sorted(anywhere.items()):
            if attr in in_init:
                continue
            problems.append((node.name, attr, sorted(methods)))
    if not problems:
        print("لا شيء: كل خصائص الصفوف تُهيَّأ في __init__")
        return 0
    print("خصائص تُكتب خارج __init__ فقط (%d):" % len(problems))
    for cls, attr, methods in problems:
        print("  %s.%s  ← %s" % (cls, attr, ", ".join(methods)))
    return 1


if __name__ == "__main__":
    sys.exit(main())
