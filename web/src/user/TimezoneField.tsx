/** 时区只从名单里选，不手填。空值时显示系统时区。 */

import { systemTimezone, timezoneChoices } from "@/user/patientForm";

export function TimezoneField({
  value,
  className,
  onChange,
}: {
  value: string;
  className?: string;
  onChange: (zone: string) => void;
}) {
  const selected = value.trim() || systemTimezone();
  return (
    <select className={className} value={selected} onChange={(event) => onChange(event.target.value)}>
      {timezoneChoices(selected).map((zone) => (
        <option key={zone} value={zone}>
          {zone}
        </option>
      ))}
    </select>
  );
}
