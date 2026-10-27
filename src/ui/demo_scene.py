"""生成几何演示画面；不是游戏截图，不读取屏幕。"""
import cv2
import numpy as np
from src.ui.contracts import FrameView


def make_frame(frame_id, timestamp, player_x):
    image = np.zeros((768, 1366, 3), dtype=np.uint8)
    for y in range(768):
        image[y, :] = (45 + y // 25, 32 + y // 45, 23 + y // 60)
    for points, color in [
        ([(0, 440), (230, 120), (560, 460), (900, 100), (1365, 450), (1365, 768), (0, 768)], (60, 57, 36)),
        ([(0, 530), (420, 250), (770, 550), (1140, 260), (1365, 490), (1365, 768), (0, 768)], (70, 73, 39))]:
        cv2.fillPoly(image, [np.array(points, np.int32)], color)
    for x1, y1, x2, y2 in [(70, 620, 1280, 620), (710, 380, 1220, 360),
                            (110, 230, 560, 230), (180, 430, 580, 430)]:
        cv2.line(image, (x1, y1 + 10), (x2, y2 + 10), (56, 74, 77), 26)
        cv2.line(image, (x1, y1), (x2, y2), (110, 179, 122), 7)
    for x, y1, y2 in [(880, 375, 620), (370, 230, 430)]:
        cv2.line(image, (x, y1), (x, y2), (121, 165, 190), 4)
        for y in range(y1, y2, 17):
            cv2.line(image, (x - 6, y), (x + 6, y + 4), (85, 128, 166), 2)
    px = int(210 + (player_x + 600) * .75)
    cv2.circle(image, (px, 572), 15, (218, 225, 240), -1)
    cv2.rectangle(image, (px - 12, 588), (px + 12, 615), (217, 165, 75), -1)
    cv2.putText(image, "YOU", (px - 18, 545), cv2.FONT_HERSHEY_SIMPLEX, .55, (245, 245, 245), 1)
    mobs = [(590, 596), (780, 596), (1070, 340)]
    for x, y in mobs:
        cv2.ellipse(image, (x, y), (22, 20), 0, 0, 360, (98, 189, 169), -1)
        cv2.circle(image, (x - 7, y - 3), 3, (28, 35, 31), -1)
        cv2.circle(image, (x + 7, y - 3), 3, (28, 35, 31), -1)
    cv2.putText(image, "M7 / SIMULATED SCENE", (38, 49), cv2.FONT_HERSHEY_SIMPLEX, .85, (197, 224, 213), 2)
    cv2.putText(image, "NO GAME CONNECTION", (38, 82), cv2.FONT_HERSHEY_SIMPLEX, .5, (160, 180, 170), 1)
    overlay = image.copy()
    cv2.rectangle(overlay, (px - 24, 552), (px + 24, 620), (241, 213, 89), 2)
    cv2.rectangle(overlay, (px - 169, 545), (px + 169, 685), (211, 115, 229), 2)
    for i, (x, y) in enumerate(mobs):
        cv2.rectangle(overlay, (x - 25, y - 24), (x + 25, y + 24), (114, 227, 137), 2)
        cv2.putText(overlay, f"mob {i+1}", (x - 25, y - 31), cv2.FONT_HERSHEY_SIMPLEX, .5, (114, 227, 137), 1)
    return FrameView(frame_id, timestamp, image, overlay, frame_id)

