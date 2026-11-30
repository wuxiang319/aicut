"""The face worker on a series folder with Chinese characters in its name (OpenCV on Windows cannot write there)."""
import pytest

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

from aicut_agent.ai import face_worker as fw  # noqa: E402


def test_imwrite_and_imread_work_in_a_folder_with_chinese_characters(tmp_path):
    folder = tmp_path / "Z-【韩剧】再婚皇后" / "01.aicut解说" / "faces"
    folder.mkdir(parents=True)
    img = np.zeros((20, 30, 3), np.uint8)
    img[:, :15] = (0, 0, 255)
    p = str(folder / "F01_1.jpg")
    assert fw.imwrite(p, img, [cv2.IMWRITE_JPEG_QUALITY, 90]) is True
    back = fw.imread(p)
    assert back is not None and back.shape == (20, 30, 3) and back[10, 3, 2] > 200   # the red half
    assert fw.imwrite(str(folder / "中文.jpg"), img) and fw.imread(str(folder / "中文.jpg")) is not None


def test_a_missing_or_empty_file_reads_as_none(tmp_path):
    assert fw.imread(str(tmp_path / "再婚.jpg")) is None
    (tmp_path / "空.jpg").write_bytes(b"")
    assert fw.imread(str(tmp_path / "空.jpg")) is None
    assert fw.imwrite(str(tmp_path / "no_such_dir" / "x.jpg"), np.zeros((2, 2, 3), np.uint8)) is False