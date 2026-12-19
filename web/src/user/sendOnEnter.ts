import type { KeyboardEvent } from "react";

/** 选字与换行留给输入法和浏览器，提交沿用页面原有的表单校验。 */
export function sendOnEnter(event: KeyboardEvent<HTMLTextAreaElement>) {
  if (
    event.key !== "Enter" || event.nativeEvent.isComposing || event.keyCode === 229 ||
    event.shiftKey || event.altKey || event.metaKey || event.ctrlKey
  ) return;
  event.preventDefault();
  if (!event.repeat) event.currentTarget.form?.requestSubmit();
}
