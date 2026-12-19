/**
 * 临时档案表单。
 * 身份到检查跟 patient_config.yaml 的 patient 段同名。
 * 追踪槽跟 trackers 同名：哪些槽出现，由服务端按已给诊断和 history 决定。
 */

import { useEffect, useMemo, useState } from "react";

import { previewOpenTrackers, type PatientCustom } from "@/api/userSession";

export type FieldSpec = {
  group: keyof PatientCustom;
  key: string;
  zh: string;
  en: string;
};

export const profileFields: FieldSpec[] = [
  { group: "identity", key: "age_band", zh: "年龄段", en: "age band" },
  { group: "identity", key: "sex", zh: "性别", en: "sex" },
  { group: "identity", key: "timezone", zh: "时区", en: "timezone" },
  { group: "pe", key: "height_cm", zh: "身高厘米", en: "height in cm" },
  { group: "pe", key: "weight_kg", zh: "体重千克", en: "weight in kg" },
  { group: "pe", key: "vision_left", zh: "左眼视力", en: "left-eye vision" },
  { group: "pe", key: "vision_right", zh: "右眼视力", en: "right-eye vision" },
  { group: "pe", key: "hearing_left", zh: "左耳听力", en: "left-ear hearing" },
  { group: "pe", key: "hearing_right", zh: "右耳听力", en: "right-ear hearing" },
  { group: "pe", key: "left_upper_muscle_strength", zh: "左上肢肌力", en: "left upper-limb strength" },
  { group: "pe", key: "right_upper_muscle_strength", zh: "右上肢肌力", en: "right upper-limb strength" },
  { group: "pe", key: "left_lower_muscle_strength", zh: "左下肢肌力", en: "left lower-limb strength" },
  { group: "pe", key: "right_lower_muscle_strength", zh: "右下肢肌力", en: "right lower-limb strength" },
  { group: "pe", key: "skin", zh: "皮肤", en: "skin" },
  { group: "pe", key: "pe_other", zh: "其他体格情况", en: "other physical findings" },
  { group: "history", key: "past_history", zh: "既往史", en: "past history" },
  { group: "history", key: "personal_history", zh: "个人史", en: "personal history" },
  { group: "history", key: "disclosed_symptoms", zh: "既往对话中提到的症状", en: "symptoms mentioned in prior conversation" },
  { group: "history", key: "past_meds", zh: "既往用药", en: "past medications" },
  { group: "history", key: "surgery", zh: "手术史", en: "surgical history" },
  { group: "history", key: "major_disease_treatment", zh: "重大疾病与治疗史", en: "major disease and treatment history" },
  { group: "current", key: "chief_complaint", zh: "近期情况", en: "recent situation" },
  { group: "current", key: "recent_meds", zh: "近期用药", en: "recent medications" },
  { group: "current", key: "allergies", zh: "过敏史", en: "allergies" },
  { group: "current", key: "diagnosis_anchor", zh: "医疗机构已给诊断", en: "diagnosis already given by a medical institution" },
  { group: "investigations", key: "laboratory", zh: "实验室检查", en: "laboratory tests" },
  { group: "investigations", key: "imaging", zh: "影像检查", en: "imaging" },
  { group: "investigations", key: "ancillary", zh: "辅助检查", en: "ancillary tests" },
  { group: "investigations", key: "pathology", zh: "病理检查", en: "pathology" },
];

export const trackerFields: FieldSpec[] = [
  { group: "trackers", key: "glucose_log", zh: "血糖记录", en: "glucose log" },
  { group: "trackers", key: "bp_log", zh: "血压记录", en: "blood pressure log" },
  { group: "trackers", key: "dyspnea_cough_sputum_log", zh: "憋喘咳嗽咳痰记录", en: "dyspnea cough sputum log" },
  { group: "trackers", key: "angina_log", zh: "心绞痛发作记录", en: "angina attack log" },
  { group: "trackers", key: "ejaculation_time_log", zh: "射精时间记录", en: "ejaculation time log" },
  { group: "trackers", key: "erection_log", zh: "勃起情况记录", en: "erection log" },
  { group: "trackers", key: "intercourse_log", zh: "同房情况记录", en: "intercourse log" },
];

export function visibleTrackers(openKeys: readonly string[]): FieldSpec[] {
  const open = new Set(openKeys);
  return trackerFields.filter((field) => open.has(field.key));
}

export function formFields(openKeys: readonly string[]): FieldSpec[] {
  return [...profileFields, ...visibleTrackers(openKeys)];
}

/** 表单打开时，按已给诊断和病史问服务端这一刻该显示哪些追踪槽。 */
export function useOpenTrackers(
  draft: ProfileDraft,
  enabled: boolean,
  initialKeys: readonly string[] = [],
): { keys: string[]; error: string } {
  const [keys, setKeys] = useState<string[]>(() => [...initialKeys]);
  const [error, setError] = useState("");
  const { diagnosis_anchor, past_history, personal_history, disclosed_symptoms, past_meds, surgery, major_disease_treatment } = draft;
  const spectrum = useMemo(
    () => ({ diagnosis_anchor, past_history, personal_history, disclosed_symptoms, past_meds, surgery, major_disease_treatment }),
    [diagnosis_anchor, past_history, personal_history, disclosed_symptoms, past_meds, surgery, major_disease_treatment],
  );
  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      void previewOpenTrackers(spectrum)
        .then((next) => {
          if (cancelled) return;
          setKeys(next);
          setError("");
        })
        .catch((reason: unknown) => {
          if (cancelled) return;
          setKeys([]);
          setError(reason instanceof Error ? reason.message : "追踪槽没有打开");
        });
    }, 300);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [enabled, spectrum]);
  return { keys, error };
}

export type ProfileDraft = Record<string, string>;

export function emptyDraft(): ProfileDraft {
  return Object.fromEntries(profileFields.map((field) => [field.key, ""]));
}

/** 浏览器报的 IANA 时区，例如 Asia/Shanghai。 */
export function systemTimezone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone.trim();
}

/** 下拉选项。系统时区和档案里已有的值放在最前，其余按运行环境给出的顺序。 */
export function timezoneChoices(current: string): string[] {
  const known = Intl.supportedValuesOf("timeZone");
  const picked = current.trim();
  const system = systemTimezone();
  const first = [system, picked].filter((zone, index, all) => zone && all.indexOf(zone) === index);
  return [...first, ...known.filter((zone) => !first.includes(zone))];
}

/** 固定档案打开时，时区空着就用系统时区。已保存的值保持不动。 */
export function draftForArchive(custom: PatientCustom | null): ProfileDraft {
  const draft = draftFromCustom(custom);
  if (!(draft.timezone ?? "").trim()) draft.timezone = systemTimezone();
  return draft;
}

/** 改其它栏时，时区还空着就记下系统时区。 */
export function writeDraftField(draft: ProfileDraft, key: string, value: string): ProfileDraft {
  const next = { ...draft, [key]: value };
  if (key !== "timezone" && value.trim() && !(next.timezone ?? "").trim()) {
    next.timezone = systemTimezone();
  }
  return next;
}

export function draftFromCustom(custom: PatientCustom | null): ProfileDraft {
  const draft: ProfileDraft = {};
  for (const field of [...profileFields, ...trackerFields]) {
    const section = custom?.[field.group] as Record<string, string | undefined> | undefined;
    draft[field.key] = section?.[field.key] ?? "";
  }
  return draft;
}

export function draftToCustom(draft: ProfileDraft, openKeys: readonly string[]): PatientCustom | null {
  const custom: PatientCustom = {};
  let any = false;
  for (const field of formFields(openKeys)) {
    const text = (draft[field.key] ?? "").trim();
    if (!text) continue;
    const section = custom[field.group] ?? {};
    (section as Record<string, string>)[field.key] = text;
    custom[field.group] = section as never;
    any = true;
  }
  return any ? custom : null;
}
