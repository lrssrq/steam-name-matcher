"use client";

import { useEffect, useRef } from "react";

interface Props {
  siteKey: string;
  onVerify: (token: string) => void;
  onError?: (message: string) => void;
}

export default function TurnstileWidget({ siteKey, onVerify, onError }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const widgetIdRef = useRef<string | null>(null);
  const onVerifyRef = useRef(onVerify);
  const onErrorRef = useRef(onError);

  useEffect(() => {
    onVerifyRef.current = onVerify;
  }, [onVerify]);

  useEffect(() => {
    onErrorRef.current = onError;
  }, [onError]);

  useEffect(() => {
    if (!siteKey || !ref.current) return;

    const tryRender = () => {
      const turnstile = (
        window as unknown as { turnstile?: TurnstileInstance }
      ).turnstile;
      if (!turnstile || !ref.current) return false;
      widgetIdRef.current = turnstile.render(ref.current, {
        sitekey: siteKey,
        theme: "dark",
        language: "zh-cn",
        callback: (token: string) => onVerifyRef.current(token),
        "error-callback": () =>
          onErrorRef.current?.("人机验证组件加载失败，请刷新页面后重试。"),
      });
      return true;
    };

    if (tryRender()) {
      const widgetId = widgetIdRef.current;
      return () => {
        const turnstile = (
          window as unknown as { turnstile?: TurnstileInstance }
        ).turnstile;
        if (turnstile && widgetId) turnstile.remove(widgetId);
        widgetIdRef.current = null;
      };
    }

    const interval = setInterval(() => {
      if (tryRender()) clearInterval(interval);
    }, 200);
    const timeout = setTimeout(() => {
      clearInterval(interval);
      if (!widgetIdRef.current) {
        onErrorRef.current?.("人机验证组件加载超时，请检查网络后重试。");
      }
    }, 20_000);

    return () => {
      clearInterval(interval);
      clearTimeout(timeout);
      const turnstile = (
        window as unknown as { turnstile?: TurnstileInstance }
      ).turnstile;
      if (turnstile && widgetIdRef.current) turnstile.remove(widgetIdRef.current);
      widgetIdRef.current = null;
    };
  }, [siteKey]);

  if (!siteKey) return null;
  return <div ref={ref} />;
}

interface TurnstileInstance {
  render: (
    container: HTMLElement,
    options: {
      sitekey: string;
      theme: "dark" | "light" | "auto";
      language: string;
      callback: (token: string) => void;
      "error-callback": () => void;
    },
  ) => string;
  remove: (widgetId: string) => void;
}
