import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "RTU 운전 진단 콘솔",
  description:
    "원문 설비명을 직접 포함하지 않는 출력 내부 가명 요약으로 상대 위험도와 진단 노출률을 탐색하는 로컬 읽기 전용 대시보드입니다. 익명화·공개 배포용이 아닙니다.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="ko">
      <body>{children}</body>
    </html>
  );
}
