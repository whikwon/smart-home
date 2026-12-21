"""Build a signed Apple Shortcut for personal iCloud Drive import."""

import plistlib
import subprocess
import tempfile
import uuid
from pathlib import Path

actions = []


def step(identifier, **params):
    uid = str(uuid.uuid4()).upper()
    actions.append(
        dict(
            WFWorkflowActionIdentifier="is.workflow.actions." + identifier,
            WFWorkflowActionParameters=dict(UUID=uid, **params),
        )
    )
    return dict(Type="ActionOutput", OutputUUID=uid)


def token(ref):
    return dict(WFSerializationType="WFTextTokenAttachment", Value=ref)


def text(*parts):
    value = ""
    refs = {}
    for part in parts:
        if isinstance(part, str):
            value += part
        else:
            refs["{%d, 1}" % len(value)] = part
            value += "\ufffc"
    return dict(WFSerializationType="WFTextTokenString", Value=dict(string=value, attachmentsByRange=refs))


stamp = step(
    "format.date",
    WFDate=text(dict(Type="CurrentDate")),
    WFDateFormatStyle="Custom",
    WFDateFormat="yyyy-MM-dd'T'HH:mm:ssXXX",
    WFTimeFormatStyle="None",
)
items = [
    "창문 열기",
    "창문 닫기",
    "환기 켜기",
    "환기 끄기",
    "청정기 켜기",
    "청정기 끄기",
    "요리 시작",
    "요리 끝",
    "기타",
]
choices = step("list", WFItems=[dict(WFItemType=0, WFValue=text(i)) for i in items])
action = step("choosefromlist", WFInput=token(choices), WFChooseFromListActionPrompt="어떤 행동을 했나요?")
note = step(
    "ask", WFInputType="Text", WFAskActionPrompt="장소와 메모 (기타 선택 시 행동 입력)", WFAllowsMultilineText=False
)
line = text(stamp, " | ", action, " | ", note)
step(
    "file.append",
    WFFilePath="AirLab-events.txt",
    WFInput=line,
    WFAppendFileWriteMode="Append",
    WFAppendOnNewLine=True,
    WFFileStorageService="iCloud Drive",
)
step("showresult", Text=line)
workflow = dict(
    WFWorkflowActions=actions,
    WFWorkflowClientVersion="2600",
    WFWorkflowIcon=dict(WFWorkflowIconStartColor=1440408063, WFWorkflowIconGlyphNumber=59511),
    WFWorkflowMinimumClientVersion=900,
    WFWorkflowTypes=[],
    WFWorkflowInputContentItemClasses=[],
)
with tempfile.TemporaryDirectory() as tmp:
    src = Path(tmp) / "공기 기록.shortcut"
    src.write_bytes(plistlib.dumps(workflow, fmt=plistlib.FMT_BINARY))
    subprocess.run(
        ["shortcuts", "sign", "--mode", "anyone", "-i", src, "-o", Path(tmp) / "signed.shortcut"], check=True
    )
    Path(__file__).with_name(src.name).write_bytes((Path(tmp) / "signed.shortcut").read_bytes())
