"use client";

import { useEffect, useRef } from "react";

const SITE_KEY = process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY || "";

interface Props {
  onVerify: (token: string) => void;
}

export default function TurnstileWidget({ onVerify }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const widgetIdRef = useRef<string | null>(null);
  const onVerifyRef = useRef(onVerify);

  useEffect(() => {
    onVerifyRef.current = onVerify;
  }, [onVerify]);

  useEffect(() => {
    if (!ref.current) return;

    const tryRender = () => {
      const t = (window as unknown as { turnstile?: TurnstileInstance }).turnstile;
      if (t && ref.current) {
        widgetIdRef.current = t.render(ref.current, {
          sitekey: SITE_KEY,
          callback: (token: string) => onVerifyRef.current(token),
        });
        return true;
      }
      return false;
    };

    if (tryRender()) {
      const w = widgetIdRef.current;
      return () => {
        const t = (window as unknown as { turnstile?: TurnstileInstance }).turnstile;
        if (t && w) t.remove(w);
        widgetIdRef.current = null;
      };
    }

    const interval = setInterval(() => {
      if (tryRender()) clearInterval(interval);
    }, 200);

    return () => {
      clearInterval(interval);
      const t = (window as unknown as { turnstile?: TurnstileInstance }).turnstile;
      if (t && widgetIdRef.current) t.remove(widgetIdRef.current);
      widgetIdRef.current = null;
    };
  }, []);

  return <div ref={ref} />;
}

interface TurnstileInstance {
  render: (
    container: HTMLElement,
    options: {
      sitekey: string;
      callback: (token: string) => void;
    },
  ) => string;
  remove: (widgetId: string) => void;
}
