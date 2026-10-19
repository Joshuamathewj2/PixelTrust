const DEFAULT_API_BASE =
  typeof window !== "undefined" &&
  (window.location.hostname === "localhost" || window.location.hostname === "127.0.0.1")
    ? "http://localhost:5000"
    : "https://pixeltrust-backend.onrender.com";

export const API_BASE = import.meta.env.VITE_API_URL || DEFAULT_API_BASE;

export async function verifyImage(imageFile, domain = "fake-news") {
  const formData = new FormData();
  formData.append("image", imageFile);
  formData.append("domain", domain);

  const response = await fetch(`${API_BASE}/verify`, {
    method: "POST",
    body: formData,
  });

  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.error || "Backend verification failed");
  }

  return data;
}

