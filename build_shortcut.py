#!/usr/bin/env python3
"""
建置原生 Apple「捷徑（Shortcuts）」檔案：網頁文字轉TXT.shortcut
- 100% 使用 Apple 原生內建動作，可透過 iCloud 同步至 iPhone、iPad 與 Mac。
- 支援從 Safari / Chrome 分享表單直接執行，或直接點開捷徑貼上網址。
- PTT 自動帶入 over18=1、濾除推文與系統發信站，並自動接回 80 欄斷行段落。
- 一般網頁自動使用 Apple 原生「從網頁取得文章」濾除廣告與雜訊。
- 完成後自動以文章標題命名為 .txt 檔，並跳出系統「分享」選單。
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import uuid

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UNSIGNED_PATH = os.path.join(BASE_DIR, "網頁文字轉TXT_未簽署.shortcut")
SIGNED_PATH = os.path.join(BASE_DIR, "網頁文字轉TXT.shortcut")

OBJ_REPLACE = "\ufffc"


def new_uuid() -> str:
    return str(uuid.uuid4()).upper()


def var_attachment(var_name: str) -> dict:
    return {
        "Value": {
            "Type": "Variable",
            "VariableName": var_name,
        },
        "WFSerializationType": "WFTextTokenAttachment",
    }


def action_output_attachment(output_uuid: str, output_name: str | None = None) -> dict:
    val = {
        "OutputUUID": output_uuid,
        "Type": "ActionOutput",
    }
    if output_name:
        val["OutputName"] = output_name
    return {
        "Value": val,
        "WFSerializationType": "WFTextTokenAttachment",
    }


def extension_input_attachment() -> dict:
    return {
        "Value": {
            "Type": "ExtensionInput",
        },
        "WFSerializationType": "WFTextTokenAttachment",
    }


def token_string(parts: list[str | dict]) -> dict:
    """組合包含純文字與變數佔位符的 WFTextTokenString。"""
    text_chunks: list[str] = []
    attachments: dict[str, dict] = {}
    pos = 0
    for part in parts:
        if isinstance(part, str):
            text_chunks.append(part)
            pos += len(part)
        else:
            attachments[f"{{{pos}, 1}}"] = part
            text_chunks.append(OBJ_REPLACE)
            pos += 1
    return {
        "Value": {
            "attachmentsByRange": attachments,
            "string": "".join(text_chunks),
        },
        "WFSerializationType": "WFTextTokenString",
    }


def var_ref(var_name: str) -> dict:
    return {"Type": "Variable", "VariableName": var_name}


def output_ref(output_uuid: str, output_name: str | None = None) -> dict:
    ref = {"OutputUUID": output_uuid, "Type": "ActionOutput"}
    if output_name:
        ref["OutputName"] = output_name
    return ref


def replace_action(
    input_att: dict,
    find: str,
    replace: str,
    regex: bool = True,
    case_sensitive: bool = False,
) -> tuple[dict, str]:
    uid = new_uuid()
    action = {
        "WFWorkflowActionIdentifier": "is.workflow.actions.text.replace",
        "WFWorkflowActionParameters": {
            "UUID": uid,
            "WFInput": input_att,
            "WFReplaceTextFind": find,
            "WFReplaceTextReplace": replace,
            "WFReplaceTextRegularExpression": regex,
            "WFReplaceTextCaseSensitive": case_sensitive,
        },
    }
    return action, uid


def build_actions() -> list[dict]:
    actions: list[dict] = []

    # 1. 從分享表單輸入中偵測網址
    u_input_urls = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.detect.link",
        "WFWorkflowActionParameters": {
            "UUID": u_input_urls,
            "WFInput": extension_input_attachment(),
        },
    })

    # 2. 判斷是否有從分享表單收到網址；沒有就跳出輸入框（預設帶入剪貼簿）
    g_url = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": g_url,
            "WFCondition": 100,  # Has Any Value
            "WFControlFlowMode": 0,
            "WFInput": {
                "Type": "Variable",
                "Variable": action_output_attachment(u_input_urls, "URL"),
            },
        },
    })

    u_first_url = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.getitemfromlist",
        "WFWorkflowActionParameters": {
            "UUID": u_first_url,
            "WFInput": action_output_attachment(u_input_urls, "URL"),
            "WFItemSpecifier": "First Item",
        },
    })

    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.setvariable",
        "WFWorkflowActionParameters": {
            "WFInput": action_output_attachment(u_first_url, "來自列表的項目"),
            "WFVariableName": "TargetURL",
        },
    })

    # Otherwise: 從剪貼簿帶入預設值並詢問網址
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": g_url,
            "WFControlFlowMode": 1,
        },
    })

    u_clip = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.getclipboard",
        "WFWorkflowActionParameters": {
            "UUID": u_clip,
        },
    })

    u_asked = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.ask",
        "WFWorkflowActionParameters": {
            "UUID": u_asked,
            "WFAskActionDefaultAnswer": token_string([output_ref(u_clip, "剪貼簿")]),
            "WFAskActionPrompt": "請貼上 PTT 或網頁文章網址",
            "WFInputType": "Text",
        },
    })

    u_asked_urls = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.detect.link",
        "WFWorkflowActionParameters": {
            "UUID": u_asked_urls,
            "WFInput": action_output_attachment(u_asked, "提供的輸入"),
        },
    })

    u_asked_first = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.getitemfromlist",
        "WFWorkflowActionParameters": {
            "UUID": u_asked_first,
            "WFInput": action_output_attachment(u_asked_urls, "URL"),
            "WFItemSpecifier": "First Item",
        },
    })

    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.setvariable",
        "WFWorkflowActionParameters": {
            "WFInput": action_output_attachment(u_asked_first, "來自列表的項目"),
            "WFVariableName": "TargetURL",
        },
    })

    # End If (g_url)
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": g_url,
            "WFControlFlowMode": 2,
        },
    })

    # 3. 判斷是否為 PTT 網址
    g_ptt = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": g_ptt,
            "WFCondition": 99,  # Contains
            "WFConditionalActionString": "ptt.cc",
            "WFControlFlowMode": 0,
            "WFInput": {
                "Type": "Variable",
                "Variable": var_attachment("TargetURL"),
            },
        },
    })

    # --- PTT 專用處理分支 ---
    u_ptt_resp = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
        "WFWorkflowActionParameters": {
            "UUID": u_ptt_resp,
            "WFURL": token_string([var_ref("TargetURL")]),
            "WFHTTPMethod": "GET",
            "ShowHeaders": True,
            "WFHTTPHeaders": {
                "Value": {
                    "WFDictionaryFieldValueItems": [
                        {
                            "WFItemType": 0,
                            "WFKey": token_string(["Cookie"]),
                            "WFValue": token_string(["over18=1"]),
                        },
                        {
                            "WFItemType": 0,
                            "WFKey": token_string(["User-Agent"]),
                            "WFValue": token_string([
                                "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                                "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
                                "Mobile/15E148 Safari/604.1"
                            ]),
                        },
                    ]
                },
                "WFSerializationType": "WFDictionaryFieldValue",
            },
        },
    })

    # 將下載的 HTML 改名為 .txt 以保留原始 HTML 標籤原始碼（避免被 Shortcuts 自動轉純文字）
    u_raw_html_file = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.setitemname",
        "WFWorkflowActionParameters": {
            "UUID": u_raw_html_file,
            "WFInput": action_output_attachment(u_ptt_resp, "URL 的內容"),
            "WFName": "ptt_raw.txt",
            "WFDontIncludeFileExtension": True,
        },
    })

    u_raw_html = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
        "WFWorkflowActionParameters": {
            "UUID": u_raw_html,
            "WFTextActionText": token_string([output_ref(u_raw_html_file, "已重新命名的項目")]),
        },
    })

    # 3a. 擷取 PTT 文章標題
    u_title_match = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.text.match",
        "WFWorkflowActionParameters": {
            "UUID": u_title_match,
            "text": token_string([output_ref(u_raw_html, "文字")]),
            "WFMatchTextPattern": r'<span class="article-meta-tag">標題</span><span class="article-meta-value">(.*?)</span>',
            "WFMatchTextCaseSensitive": False,
        },
    })

    u_title_group = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.text.match.getgroup",
        "WFWorkflowActionParameters": {
            "UUID": u_title_group,
            "matches": action_output_attachment(u_title_match, "符合項目"),
            "WFGetGroupType": "Group At Index",
            "WFGroupIndex": 1,
        },
    })

    act, u_title_clean = replace_action(
        action_output_attachment(u_title_group, "來自符合項目的文字"),
        r"<[^>]+>",
        "",
        regex=True,
    )
    actions.append(act)

    # 若標題為空則給預設標題
    g_title = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": g_title,
            "WFCondition": 100,  # Has Any Value
            "WFControlFlowMode": 0,
            "WFInput": {
                "Type": "Variable",
                "Variable": action_output_attachment(u_title_clean, "更新後的文字"),
            },
        },
    })
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.setvariable",
        "WFWorkflowActionParameters": {
            "WFInput": action_output_attachment(u_title_clean, "更新後的文字"),
            "WFVariableName": "ArticleTitle",
        },
    })
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": g_title,
            "WFControlFlowMode": 1,
        },
    })
    u_default_title = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
        "WFWorkflowActionParameters": {
            "UUID": u_default_title,
            "WFTextActionText": "PTT文章",
        },
    })
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.setvariable",
        "WFWorkflowActionParameters": {
            "WFInput": action_output_attachment(u_default_title, "文字"),
            "WFVariableName": "ArticleTitle",
        },
    })
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": g_title,
            "WFControlFlowMode": 2,
        },
    })

    # 3b. 清理 PTT 內文（去頭尾雜訊、去推文、去標籤、解碼符號、智慧接回 80 欄斷行段落）
    ptt_pipeline: list[tuple[str, str, bool]] = [
        (r'(?s)^.*?<div id="main-content"[^>]*>', "", True),
        (r'(?s)<div class="article-metaline(?:-right)?">.*?</div>', "", True),
        (r'(?s)<div class="richcontent">.*?</div>', "", True),
        (r'(?s)(?:--\s*\n)?<span class="f2">※ 發信站: 批踢踢實業坊.*$', "", True),
        (r'(?s)<div class="push">.*$', "", True),
        (r"<[^>]+>", "", True),
        ("&amp;", "&", False),
        ("&lt;", "<", False),
        ("&gt;", ">", False),
        ("&quot;", '"', False),
        ("&#39;", "'", False),
        ("&nbsp;", " ", False),
        (r"\r\n?", "\n", True),
        (r"[ \t]+\n", "\n", True),
        (r"\n{3,}", "\n\n", True),
        (r"^\s+|\s+$", "", True),
        # PTT 智慧段落還原（解決手機閱讀器斷字、標點符號獨行問題）
        (r"\n{2,}", "<<<PARA>>>", True),
        (r"\n([。，、：；！？）」』》】…—.,:;!?)])", "$1", True),
        (r"([A-Za-z0-9])\n([A-Za-z0-9(\"\'])", "$1 $2", True),
        (
            r'([^\n。！？…」』）》”"：:\-=*─])\n(?![\-_=*─]{4,}|「|『|http|[•●]|註[一二三四五六七八九十\d]|\d+[\.\)、])',
            "$1",
            True,
        ),
        (
            r'([^\n]{36,}[。！？…」』）》”"])\n(?![\-_=*─]{4,}|「|『|http|[•●]|註[一二三四五六七八九十\d]|\d+[\.\)、])',
            "$1",
            True,
        ),
        ("<<<PARA>>>", "\n\n", False),
    ]

    curr_att = action_output_attachment(u_raw_html, "文字")
    for find_pat, repl_str, is_regex in ptt_pipeline:
        act, uid = replace_action(curr_att, find_pat, repl_str, regex=is_regex)
        actions.append(act)
        curr_att = action_output_attachment(uid, "更新後的文字")

    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.setvariable",
        "WFWorkflowActionParameters": {
            "WFInput": curr_att,
            "WFVariableName": "ArticleBody",
        },
    })

    # --- Otherwise：一般文章網頁（使用 Apple 原生 Safari 閱讀器）---
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": g_ptt,
            "WFControlFlowMode": 1,
        },
    })

    u_article = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.getarticle",
        "WFWorkflowActionParameters": {
            "UUID": u_article,
            "WFWebPage": token_string([var_ref("TargetURL")]),
        },
    })

    u_gen_title = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.properties.articles",
        "WFWorkflowActionParameters": {
            "UUID": u_gen_title,
            "WFContentItemPropertyName": "Title",
            "WFInput": action_output_attachment(u_article, "文章"),
        },
    })
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.setvariable",
        "WFWorkflowActionParameters": {
            "WFInput": action_output_attachment(u_gen_title, "標題"),
            "WFVariableName": "ArticleTitle",
        },
    })

    u_gen_body = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.properties.articles",
        "WFWorkflowActionParameters": {
            "UUID": u_gen_body,
            "WFContentItemPropertyName": "Body",
            "WFInput": action_output_attachment(u_article, "文章"),
        },
    })
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.setvariable",
        "WFWorkflowActionParameters": {
            "WFInput": action_output_attachment(u_gen_body, "內文"),
            "WFVariableName": "ArticleBody",
        },
    })

    # End If (g_ptt)
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
        "WFWorkflowActionParameters": {
            "GroupingIdentifier": g_ptt,
            "WFControlFlowMode": 2,
        },
    })

    # 4. 清理檔名中的非法字元
    act, u_safe_name = replace_action(
        var_attachment("ArticleTitle"),
        r'[\\/:*?"<>|\r\n\t]+',
        " ",
        regex=True,
    )
    actions.append(act)

    # 5. 組合最終文字（標題 + 空行 + 內文）
    u_final_text = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
        "WFWorkflowActionParameters": {
            "UUID": u_final_text,
            "WFTextActionText": token_string([
                var_ref("ArticleTitle"),
                "\n\n",
                var_ref("ArticleBody"),
            ]),
        },
    })

    # 6. 命名為 <文章標題>.txt 檔案
    u_txt_file = new_uuid()
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.setitemname",
        "WFWorkflowActionParameters": {
            "UUID": u_txt_file,
            "WFInput": action_output_attachment(u_final_text, "文字"),
            "WFName": token_string([output_ref(u_safe_name, "更新後的文字"), ".txt"]),
            "WFDontIncludeFileExtension": True,
        },
    })

    # 7. 跳出系統「分享」選單（可存到檔案 App 或直接丟進手機閱讀器）
    actions.append({
        "WFWorkflowActionIdentifier": "is.workflow.actions.share",
        "WFWorkflowActionParameters": {
            "WFInput": action_output_attachment(u_txt_file, "已重新命名的項目"),
        },
    })

    return actions


def main() -> None:
    shortcut_plist = {
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowIcon": {
            "WFWorkflowIconStartColor": 431817727,  # 青綠色圖示
            "WFWorkflowIconGlyphNumber": 59722,     # 文件文字圖示
        },
        "WFWorkflowClientVersion": "2605.0.5",
        "WFWorkflowOutputContentItemClasses": [],
        "WFWorkflowHasOutputFallback": False,
        "WFWorkflowActions": build_actions(),
        "WFWorkflowInputContentItemClasses": [
            "WFURLContentItem",
            "WFSafariWebPageContentItem",
            "WFStringContentItem",
        ],
        "WFWorkflowImportQuestions": [],
        "WFWorkflowTypes": ["ActionExtension"],
        "WFQuickActionSurfaces": [],
        "WFWorkflowHasShortcutInputVariables": True,
    }

    with open(UNSIGNED_PATH, "wb") as f:
        plistlib.dump(shortcut_plist, f, fmt=plistlib.FMT_BINARY)

    proc = subprocess.run(
        [
            "shortcuts",
            "sign",
            "--mode",
            "anyone",
            "--input",
            UNSIGNED_PATH,
            "--output",
            SIGNED_PATH,
        ],
        capture_output=True,
        text=True,
    )

    if proc.returncode == 0:
        if os.path.exists(UNSIGNED_PATH):
            os.remove(UNSIGNED_PATH)
        print(f"成功產生並簽署捷徑檔：{SIGNED_PATH}")
    else:
        err = (proc.stderr or proc.stdout).strip()
        print(f"已產生未簽署捷徑檔：{UNSIGNED_PATH}")
        print(f"無法完成 Apple 官方簽署：{err}")
        if "iCloud" in err:
            print("請先在 Mac「系統設定」登入 Apple 帳號（iCloud），再重新執行本腳本即可完成簽署。")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
