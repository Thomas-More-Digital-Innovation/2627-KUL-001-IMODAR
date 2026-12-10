import { ApiError } from './http.ts';

/**
 * Uploads one file as multipart form data and reports progress (0–1). XMLHttpRequest is used because
 * fetch cannot report upload progress, which matters for gigabyte vocabulary downloads.
 */
export function uploadFile<T>(
  path: string,
  file: File,
  onprogress: (fraction: number) => void = () => {},
): Promise<T> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('POST', path);
    request.responseType = 'json';
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) onprogress(event.loaded / event.total);
    };
    request.onload = () => {
      const body: unknown = request.response;
      if (request.status >= 200 && request.status < 300) return resolve(body as T);
      const detail =
        body && typeof body === 'object' && 'detail' in body && typeof body.detail === 'string'
          ? body.detail
          : 'The upload failed.';
      reject(new ApiError(request.status, detail));
    };
    request.onerror = () => reject(new ApiError(0, 'The upload was interrupted. Try again.'));
    const form = new FormData();
    form.append('file', file);
    request.send(form);
  });
}
