"""Slew a Seestar S30 to a named object through the local seestar-wormhole proxy and stack it.

Run with ~/code/.venv-stars/bin/python observe.py --target M31
Add --download (or -d) to download files from a previous observation of the target.
"""

import argparse
import datetime as dt
import math
import os
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import astroscrappy
import numpy as np
import seestarpy as ssp
from astropy.io import fits
from astropy.visualization import ImageNormalize, PercentileInterval
from astropy.visualization.stretch import BaseStretch
from PIL import Image
from scipy.optimize import curve_fit
from seestarpy import connection as conn
from seestarpy import data, plan, raw, ui

WORMHOLE_IP = "127.0.0.1"
HTTP_PORT = 8080  # seestar-wormhole maps the telescope's HTTP port 80 to local 8080
ALIAS = "wormhole"

MIN_ALTITUDE_DEG = 30
EXPOSURE_MS = 60000
STACK_MINUTES = 5
TEST_WRITE_MARGIN_S = 10
MIDTONE = 0.25
JPEG_INTERVAL_PERCENT = 99.5
COVERAGE_FRACTION = 0.9
COSMIC_SATURATION = 65000
COSMIC_GAIN = 0.1
COSMIC_READNOISE = 6.5
COSMIC_OBJLIM = 20
COSMIC_RING_RATIO = 3.0
STAR_SIGMA = 8
MAX_STARS = 50
STAR_HALF = 5
GAUSSIAN_RESIDUAL_LIMIT = 0.2
NON_GAUSSIAN_FRACTION = 0.15
FOCUS_LIMIT_RAW_PX = 2.5
MIN_STARS_TO_JUDGE = 5

DOWNLOAD_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "downloads")
IMAGE_SUFFIXES = (".fit", ".fits", ".jpg", ".jpeg")
SUB_SUFFIX = "_sub"
BAYER_CHANNELS = {"R": 0, "G": 1, "B": 2}


def altitude_deg(ra_hours, dec_deg, lat_deg, lon_deg, when):
    jd = when.timestamp() / 86400 + 2440587.5
    days = jd - 2451545.0
    gmst = (18.697374558 + 24.06570982441908 * days) % 24
    lst = (gmst + lon_deg / 15) % 24
    hour_angle = math.radians((lst - ra_hours) * 15)
    lat = math.radians(lat_deg)
    dec = math.radians(dec_deg)
    sin_alt = math.sin(lat) * math.sin(dec) + math.cos(lat) * math.cos(dec) * math.cos(hour_angle)
    return math.degrees(math.asin(sin_alt))


def site_location():
    lon_deg, lat_deg = raw.get_user_location(ips=ALIAS)["result"]
    return lat_deg, lon_deg


def normalise(text):
    return "".join(text.lower().split())


def file_url(folder, filename):
    path = urllib.parse.quote(f"MyWorks/{folder}/{filename}", safe="/")
    return f"http://{WORMHOLE_IP}:{HTTP_PORT}/{path}"


def file_exists(folder, filename):
    request = urllib.request.Request(file_url(folder, filename), method="HEAD")
    try:
        urllib.request.urlopen(request, timeout=30).close()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise
    return True


def saved_images(folder):
    files = data.list_folder_contents(folder, ips=ALIAS)
    names = {
        name for name in files
        if name.endswith(IMAGE_SUFFIXES) and not name.endswith("_thn.jpg")
    }
    # The telescope's file listing leaves out the JPEG that goes with each stack,
    # so look for it directly on the web server.
    if not folder.endswith(SUB_SUFFIX):
        for name in [n for n in names if n.endswith((".fit", ".fits"))]:
            jpg = os.path.splitext(name)[0] + ".jpg"
            if jpg not in names and file_exists(folder, jpg):
                names.add(jpg)
    return names


def available_images(keyword):
    key = normalise(keyword)
    folders = sorted(folder for folder in data.list_folders(ips=ALIAS) if key in normalise(folder))
    return {folder: saved_images(folder) for folder in folders}


def select_images(images):
    chosen = {}
    bases = {folder[:-len(SUB_SUFFIX)] if folder.endswith(SUB_SUFFIX) else folder for folder in images}
    for base in sorted(bases):
        if images.get(base):
            chosen[base] = images[base]
        elif images.get(base + SUB_SUFFIX):
            chosen[base + SUB_SUFFIX] = images[base + SUB_SUFFIX]
    return chosen


def check_telescope_files(keyword):
    found = select_images(available_images(keyword))
    total = sum(len(files) for files in found.values())
    if total == 0:
        print(f"No image files matching {keyword!r} are on the telescope.")
        return found

    for folder, files in found.items():
        print(f"{folder}:")
        for filename in sorted(files):
            print(f"  {filename}")
    print(f"{total} file(s) available on the telescope.")
    return found


def download_file(folder, filename, dest):
    os.makedirs(dest, exist_ok=True)
    local_path = os.path.join(dest, filename)
    try:
        with urllib.request.urlopen(file_url(folder, filename), timeout=60) as resp, open(local_path, "wb") as out:
            shutil.copyfileobj(resp, out)
    except Exception:
        if os.path.exists(local_path):
            os.remove(local_path)
        raise
    return local_path


def download_images(found):
    total = 0
    for folder, files in found.items():
        dest = os.path.join(DOWNLOAD_ROOT, folder)
        for filename in sorted(files):
            try:
                download_file(folder, filename, dest)
                total += 1
            except (urllib.error.URLError, OSError) as exc:
                print(f"Failed to download {filename}: {exc}")
        print(f"Downloaded {total} file(s) so far from {folder} to {dest}")
    return total


def parse_args():
    parser = argparse.ArgumentParser(description="Slew the Seestar to a target, stack it, and download the results.")
    parser.add_argument("-t", "--target", required=True, help="Object name, e.g. M31, M45, NGC 7000")
    parser.add_argument("-n", "--name", help="Unique name for this observation (default: <target>_<datetime>)")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("-d", "--download", action="store_true", help="Download files from a previous observation of the target")
    modes.add_argument("-i", "--image", action="store_true", help="Create JPEGs from previously downloaded FITS files of the target")
    return parser.parse_args()


class MidtoneStretch(BaseStretch):
    identifier = "midtone"

    def __init__(self, midtone=MIDTONE):
        super().__init__()
        self.midtone = midtone

    def __call__(self, values, clip=True, out=None):
        values = np.clip(np.asarray(values, dtype=float), 0, 1) if clip else np.asarray(values, dtype=float)
        m = self.midtone
        return ((m - 1) * values) / ((2 * m - 1) * values - m)


def debayer(raw_data, pattern):
    cells = {(0, 0): pattern[0], (0, 1): pattern[1], (1, 0): pattern[2], (1, 1): pattern[3]}
    height, width = (raw_data.shape[0] // 2) * 2, (raw_data.shape[1] // 2) * 2
    raw_data = raw_data[:height, :width]
    rgb = np.zeros((height // 2, width // 2, 3), dtype=np.float32)
    counts = np.zeros(3, dtype=np.float32)
    for (dy, dx), colour in cells.items():
        index = BAYER_CHANNELS[colour]
        rgb[..., index] += raw_data[dy::2, dx::2]
        counts[index] += 1
    return rgb / counts


def remove_cosmics(plane):
    mask, cleaned = astroscrappy.detect_cosmics(
        plane,
        satlevel=COSMIC_SATURATION,
        gain=COSMIC_GAIN,
        readnoise=COSMIC_READNOISE,
        objlim=COSMIC_OBJLIM,
        sepmed=False,
    )
    padded = np.pad(plane, 1, mode="edge")
    height, width = plane.shape
    ring = sum(
        padded[1 + dy:1 + dy + height, 1 + dx:1 + dx + width]
        for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dy, dx) != (0, 0)
    ) / 8
    keep = mask & (plane > COSMIC_RING_RATIO * ring)
    result = plane.copy()
    result[keep] = cleaned[keep]
    return result


def remove_mosaic_cosmics(mosaic):
    cleaned = mosaic.copy()
    for dy in (0, 1):
        for dx in (0, 1):
            cleaned[dy::2, dx::2] = remove_cosmics(mosaic[dy::2, dx::2])
    return cleaned


def read_frame(path):
    with fits.open(path) as hdul:
        pixels = np.asarray(hdul[0].data, dtype=np.float32)
        pattern = hdul[0].header.get("BAYERPAT")
    if pixels.ndim == 3 and pixels.shape[0] == 3:
        return np.stack([remove_cosmics(plane) for plane in pixels], axis=-1), 0.5
    if pixels.ndim == 2 and pattern:
        return debayer(remove_mosaic_cosmics(pixels), pattern.upper()), 2.0
    if pixels.ndim == 2:
        return remove_cosmics(pixels)[..., np.newaxis], 1.0
    raise ValueError(f"Unsupported FITS shape {pixels.shape} in {path}")


def find_stars(luminance):
    median = np.median(luminance)
    sigma = 1.4826 * np.median(np.abs(luminance - median))
    threshold = median + STAR_SIGMA * sigma
    padded = np.pad(luminance, STAR_HALF, mode="constant", constant_values=-np.inf)
    height, width = luminance.shape
    local_max = np.full(luminance.shape, -np.inf)
    for dy in range(-STAR_HALF, STAR_HALF + 1):
        for dx in range(-STAR_HALF, STAR_HALF + 1):
            local_max = np.maximum(local_max, padded[STAR_HALF + dy:STAR_HALF + dy + height, STAR_HALF + dx:STAR_HALF + dx + width])
    peaks = (luminance == local_max) & (luminance > threshold)
    peaks[:STAR_HALF + 1, :] = peaks[-STAR_HALF - 1:, :] = False
    peaks[:, :STAR_HALF + 1] = peaks[:, -STAR_HALF - 1:] = False
    ys, xs = np.nonzero(peaks)
    order = np.argsort(luminance[ys, xs])[::-1][:MAX_STARS]
    return list(zip(ys[order], xs[order]))


def gaussian_2d(coords, amplitude, x0, y0, sigma_x, sigma_y, offset):
    x, y = coords
    return offset + amplitude * np.exp(-((x - x0) ** 2 / (2 * sigma_x ** 2) + (y - y0) ** 2 / (2 * sigma_y ** 2)))


def fit_star(luminance, y, x):
    cutout = luminance[y - STAR_HALF:y + STAR_HALF + 1, x - STAR_HALF:x + STAR_HALF + 1].astype(np.float64)
    border = np.concatenate([cutout[0], cutout[-1], cutout[:, 0], cutout[:, -1]])
    data_values = cutout - np.median(border)
    amplitude = data_values[STAR_HALF, STAR_HALF]
    if amplitude <= 0:
        return False, None
    grid = np.arange(-STAR_HALF, STAR_HALF + 1)
    xx, yy = np.meshgrid(grid, grid)
    try:
        params, _ = curve_fit(
            gaussian_2d,
            (xx.ravel(), yy.ravel()),
            data_values.ravel(),
            p0=[amplitude, 0, 0, 1.5, 1.5, 0],
            bounds=([0, -STAR_HALF, -STAR_HALF, 0.3, 0.3, -np.inf], [np.inf, STAR_HALF, STAR_HALF, 6, 6, np.inf]),
            maxfev=2000,
        )
    except (RuntimeError, ValueError):
        return False, None
    model = gaussian_2d((xx, yy), *params)
    residual = np.sqrt(np.mean((model - data_values) ** 2)) / amplitude
    return residual <= GAUSSIAN_RESIDUAL_LIMIT, (abs(params[3]) + abs(params[4])) / 2


def star_check(luminance, raw_px_per_array_px=1.0):
    stars = find_stars(luminance)
    if len(stars) < MIN_STARS_TO_JUDGE:
        return True, 0, len(stars), None, "too few stars to judge"
    fits = [fit_star(luminance, y, x) for y, x in stars]
    bad = sum(not gaussian for gaussian, _ in fits)
    widths = [sigma for _, sigma in fits if sigma is not None]
    focus = float(np.median(widths)) * raw_px_per_array_px if widths else float("inf")
    reasons = []
    if bad / len(stars) > NON_GAUSSIAN_FRACTION:
        reasons.append(f"{bad} of {len(stars)} stars are not Gaussian")
    if focus > FOCUS_LIMIT_RAW_PX:
        reasons.append(f"stars are out of focus (median width {focus:.2f} raw px)")
    return not reasons, bad, len(stars), focus, "; ".join(reasons)


def find_shift(reference, frame):
    reference = reference - np.median(reference)
    frame = frame - np.median(frame)
    correlation = np.fft.ifft2(np.fft.fft2(reference) * np.conj(np.fft.fft2(frame))).real
    peak = np.unravel_index(np.argmax(correlation), correlation.shape)
    return tuple(
        int(p) if p <= size // 2 else int(p) - size
        for p, size in zip(peak, correlation.shape)
    )


def place(frame, dy, dx):
    height, width = frame.shape[:2]
    placed = np.zeros_like(frame)
    mask = np.zeros((height, width), dtype=np.float32)
    ys = slice(max(0, -dy), min(height, height - dy))
    xs = slice(max(0, -dx), min(width, width - dx))
    yd = slice(ys.start + dy, ys.stop + dy)
    xd = slice(xs.start + dx, xs.stop + dx)
    placed[yd, xd] = frame[ys, xs]
    mask[yd, xd] = 1
    return placed, mask


def stack_frames(paths):
    total = None
    count = None
    reference = None
    for path in paths:
        frame, raw_px_per_array_px = read_frame(path)
        luminance = frame.mean(axis=2)
        usable, _, _, _, reason = star_check(luminance, raw_px_per_array_px)
        if not usable:
            print(f"  ignored {os.path.basename(path)}: {reason}")
            continue
        if reference is None:
            reference = luminance
            shift = (0, 0)
        else:
            shift = find_shift(reference, luminance)
        placed, mask = place(frame, *shift)
        if total is None:
            total = np.zeros(frame.shape, dtype=np.float64)
            count = np.zeros(frame.shape[:2], dtype=np.float64)
        total += placed
        count += mask
    if total is None:
        return None
    covered = count >= COVERAGE_FRACTION * count.max()
    rows = np.where(covered.any(axis=1))[0]
    cols = np.where(covered.any(axis=0))[0]
    stack = total / np.maximum(count, 1)[..., np.newaxis]
    return stack[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]


def save_jpeg(stack, path):
    scaled = np.zeros(stack.shape, dtype=np.uint8)
    for channel in range(stack.shape[2]):
        norm = ImageNormalize(
            stack[..., channel],
            interval=PercentileInterval(JPEG_INTERVAL_PERCENT),
            stretch=MidtoneStretch(MIDTONE),
        )
        scaled[..., channel] = np.round(np.asarray(norm(stack[..., channel])) * 255).astype(np.uint8)
    if scaled.shape[2] == 1:
        image = Image.fromarray(scaled[..., 0], mode="L")
    else:
        image = Image.fromarray(scaled, mode="RGB")
    image.save(path, quality=95)


def has_jpeg(folder):
    if not os.path.isdir(folder):
        return False
    return any(
        name.lower().endswith((".jpg", ".jpeg")) and not name.lower().endswith("_thn.jpg")
        for name in os.listdir(folder)
    )


def fits_names(folder):
    if not os.path.isdir(folder):
        return []
    return sorted(
        name for name in os.listdir(folder)
        if name.lower().endswith((".fit", ".fits")) and "failed" not in name.lower()
    )


def ensure_jpeg(base):
    main_dir = os.path.join(DOWNLOAD_ROOT, base)
    sub_dir = main_dir + SUB_SUFFIX
    if has_jpeg(main_dir):
        print(f"{base}: JPEG already available")
        return None

    stacked = fits_names(main_dir)
    if stacked:
        sources = [os.path.join(main_dir, name) for name in stacked]
    else:
        sources = [os.path.join(sub_dir, name) for name in fits_names(sub_dir)]
    if not sources:
        print(f"{base}: no FITS files to make a JPEG from")
        return None

    print(f"{base}: stacking {len(sources)} FITS file(s)")
    stack = stack_frames(sources)
    if stack is None:
        print(f"{base}: no usable FITS files, no JPEG created")
        return None
    os.makedirs(main_dir, exist_ok=True)
    out = os.path.join(main_dir, f"{base}_stack.jpg")
    save_jpeg(stack, out)
    print(f"{base}: created {out}")
    return out


def make_jpegs_for(folders):
    bases = sorted({folder[:-len(SUB_SUFFIX)] if folder.endswith(SUB_SUFFIX) else folder for folder in folders})
    for base in bases:
        ensure_jpeg(base)


def process_local(keyword):
    key = normalise(keyword)
    local = [
        name for name in sorted(os.listdir(DOWNLOAD_ROOT)) if os.path.isdir(os.path.join(DOWNLOAD_ROOT, name)) and key in normalise(name)
    ] if os.path.isdir(DOWNLOAD_ROOT) else []
    if not local:
        print(f"No downloaded files matching {keyword!r}.")
        return
    make_jpegs_for(local)


def check_target(name):
    lat_deg, lon_deg = site_location()

    try:
        ra_hours, dec_deg = plan.resolve_name(name)
    except (LookupError, ConnectionError) as exc:
        sys.exit(f"Could not look up {name!r}: {exc}")

    alt = altitude_deg(ra_hours, dec_deg, lat_deg, lon_deg, dt.datetime.now(dt.timezone.utc))
    print(f"{name}: RA {ra_hours:.4f} h, Dec {dec_deg:.4f} deg, altitude {alt:.1f} deg")

    if alt < MIN_ALTITUDE_DEG:
        sys.exit(f"{name} is below {MIN_ALTITUDE_DEG} deg. Choose another object.")

    return ra_hours, dec_deg


def ask_new_or_download():
    while True:
        answer = input("Start a new observation or download files from a previous one? [new/download]: ").strip().lower()
        if answer in ("new", "n"):
            return "new"
        if answer in ("download", "d"):
            return "download"
        print("Please answer 'new' or 'download'.")


def download_previous(keyword):
    found = check_telescope_files(keyword)
    if found:
        download_images(found)
        make_jpegs_for(found)


def plate_solve_failed(goto):
    if goto["state"] == "fail":
        return True
    return raw.get_last_solve_result().get("code", 0) != 0


def new_images(name, existing):
    current = select_images(available_images(name))
    new = {folder: files - existing.get(folder, set()) for folder, files in current.items()}
    return {folder: files for folder, files in new.items() if files}


def has_stars(paths):
    for path in paths:
        frame, _ = read_frame(path)
        if find_stars(frame.mean(axis=2)):
            return True
    return False


def ask_continue_stack():
    while True:
        answer = input("Continue with the 5 minute stack? [yes/no]: ").strip().lower()
        if answer in ("yes", "y"):
            return True
        if answer in ("no", "n"):
            return False
        print("Please answer 'yes' or 'no'.")


def start_observation(name, observation):
    ra_hours, dec_deg = check_target(name)

    print("Stopping any running view")
    ui.stop_view(ips=ALIAS)

    print("Setting stack exposure to", EXPOSURE_MS // 1000, "s")
    raw.set_setting(
        exp_ms={"stack_l": EXPOSURE_MS},
        stack={"save_discrete_frame": True},
        ips=ALIAS,
    )

    print("Slewing to", name, "as", observation)
    result = ssp.goto_target(observation, ra=ra_hours, dec=dec_deg, ips=ALIAS, timeout=300)
    print("Goto result:", result["state"])

    existing = available_images(observation)

    if plate_solve_failed(result):
        print("Plate solve failed after the goto. Running a", EXPOSURE_MS // 1000, "s test exposure")
        ui.start_stack(ips=ALIAS)
        time.sleep(EXPOSURE_MS / 1000 + TEST_WRITE_MARGIN_S)

        test_files = new_images(observation, existing)
        download_images(test_files)
        test_frames = [
            os.path.join(DOWNLOAD_ROOT, folder, filename)
            for folder, files in test_files.items()
            for filename in sorted(files)
            if filename.lower().endswith((".fit", ".fits"))
        ]
        if not test_frames:
            print("No test exposure file was retrieved from the telescope.")
        if not has_stars(test_frames):
            print("No stars found in the test exposure. The telescope may be clouded over or the enclosure may be closed.")
            if not ask_continue_stack():
                ui.stop_view(ips=ALIAS)
                return
        else:
            print("Stars found in the test exposure")

    print("Starting stack")
    ui.start_stack(ips=ALIAS)

    time.sleep(STACK_MINUTES * 60)

    view = raw.get_view_state(ips=ALIAS)["result"]["View"]
    if ((view) and (view['Stack']['stacked_frame'] == 0)) :
        print("No images were captured. This may be due to cloud cover")
    elif ((view) and (view['Stack']['stacked_frame'] > 0 and view['Stack']['dropped_frame'] > 0)):
        print(f"Some frames ({view['Stack']['dropped_frame']}) were dropped from the stack")
    else:
        print("View state:", view)

    if view and view['Stack']['stacked_frame'] > 0:
        to_download = new_images(observation, existing)
        if to_download:
            download_images(to_download)
            make_jpegs_for(to_download)


def main():
    args = parse_args()

    if args.image:
        process_local(args.target)
        return

    conn.AVAILABLE_IPS[ALIAS] = WORMHOLE_IP

    mode = "download" if args.download else ask_new_or_download()
    if mode == "download":
        download_previous(args.target)
    else:
        observation = args.name or f"{args.target}_{dt.datetime.now():%Y%m%d_%H%M%S}"
        start_observation(args.target, observation)


if __name__ == "__main__":
    main()
