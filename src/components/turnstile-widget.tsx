"use client";

import { useEffect, useRef } from "react";

const SITE_KEY = process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY || "";

interface Props {
  onVerify: (token: string) => void;
  onExpire: () => void;
}

export default function TurnstileWidget({ onVerify, onExpire }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const rendered = useRef(false);

  // Stable callback refs to avoid re-rendering the widget
  const onVerifyRef = useRef(onVerify);
  onVerifyRef.current = onVerify;
  const onExpireRef = useRef(onExpire);
  onExpireRef.current = onExpire;

  useEffect(() => {
    if (rendered.current || !ref.current) return;

    const tryRender = () => {
      const t = (window as unknown as { turnstile?: TurnstileInstance }).turnstile;
      if (t && ref.current) {
        rendered.current = true;
        t.render(ref.current, {
          sitekey: SITE_KEY,
          callback: (token: string) => onVerifyRef.current(token),
          "expired-callback": () => onExpireRef.current(),
        });
        return true;
      }
      return false;
    };

    if (tryRender()) return;

    // Poll until the Turnstile script loads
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
      "expired-callback": () => void;
    },
  ) => string;
  remove: (widgetId: string) => void;
}
