"use client";

import { useEffect, useRef } from "react";

const SITE_KEY = process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY || "";

interface Props {
  onVerify: (token: string) => void;
}

export default function TurnstileWidget({ onVerify }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const rendered = useRef(false);

  const onVerifyRef = useRef(onVerify);
  onVerifyRef.current = onVerify;

  useEffect(() => {
    if (rendered.current || !ref.current) return;

    const tryRender = () => {
      const t = (window as unknown as { turnstile?: TurnstileInstance })
        .turnstile;
      if (t && ref.current) {
        rendered.current = true;
        t.render(ref.current, {
          sitekey: SITE_KEY,
          callback: (token: string) => onVerifyRef.current(token),
          "refresh-expired": "auto",
        });
        return true;
      }
      return false;
    };

    if (tryRender()) return;

    const interval = setInterval(() => {
      if (tryRender()) clearInterval(interval);
    }, 200);

    return () => clearInterval(interval);
  }, []);

  return <div ref={ref} />;
}

interface TurnstileInstance {
  render: (
    container: HTMLElement,
    options: {
      sitekey: string;
      callback: (token: string) => void;
      "refresh-expired"?: "auto" | "manual";
    },
  ) => string;
}
