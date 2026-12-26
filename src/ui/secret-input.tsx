import { Eye, EyeOff } from "lucide-react";
import { useLayoutEffect, useRef, useState, type InputHTMLAttributes } from "react";
import { cx, IconButton, Input } from "./primitives";

/** A field for a password, key or connection string: hidden until the person looks at what they typed. `what`: its name on the button. */
export function SecretInput({ what, className, ...p }: Omit<InputHTMLAttributes<HTMLInputElement>, "type"> & { what: string }) {
  const [shown, setShown] = useState(false);
  const box = useRef<HTMLSpanElement>(null);
  const cursor = useRef<[number | null, number | null]>(undefined);
  const input = () => box.current!.querySelector("input")!;
  useLayoutEffect(() => { if (cursor.current) input().setSelectionRange(...cursor.current); }, [shown]); // the browser moves it when the type changes
  return (
    <span ref={box} className="relative block">
      <Input autoCorrect="off" autoCapitalize="off" {...p} type={shown ? "text" : "password"} className={cx("pr-9", className)} />
      <IconButton label={`${shown ? "Hide" : "Show"} ${what}`} icon={shown ? EyeOff : Eye} className="absolute top-0.5 right-0.5"
        onMouseDown={(e) => e.preventDefault() /* the field keeps the keyboard */}
        onClick={() => { cursor.current = [input().selectionStart, input().selectionEnd]; setShown(!shown); }} />
    </span>
  );
}
