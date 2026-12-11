"""Make the workbench clipboard write use the browser's default clipboard instead of forcing "clipboard".

The minified identifiers change between code-server releases, so match the shape, not the names,
and fail the build unless there is exactly one occurrence before and none after.
"""
import re
import sys

ID = r"[A-Za-z_$][\w$]*"
PATTERN = re.compile(
    rf'writeText\(({ID}),({ID})\)\{{return ({ID})\.writeText\(\2,\1==="p"\?"selection":"clipboard"\)\}}'
)

path = sys.argv[1]
text = open(path, encoding="utf-8").read()
matches = PATTERN.findall(text)
if len(matches) != 1:
    sys.exit(f"expected exactly one clipboard writeText in {path}, found {len(matches)}")
patched = PATTERN.sub(lambda m: f'writeText({m[1]},{m[2]}){{return {m[3]}.writeText({m[2]},{m[1]}==="p"?"selection":void 0)}}', text)
if PATTERN.search(patched) or 'selection":void 0)}' not in patched:
    sys.exit("clipboard patch did not apply")
open(path, "w", encoding="utf-8").write(patched)
print("clipboard patch applied")
