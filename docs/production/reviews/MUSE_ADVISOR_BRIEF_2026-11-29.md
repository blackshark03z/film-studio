# FilmStudio — ý kiến advisor gửi Claude xem xét

**29/11/2026 · `D:/FilmStudio` · `main@a547a038` · Phiên bản chạy S4: `778b0c91` · Phạm vi: audit và tư vấn.**

**Đề nghị giữ cổng Muse và prompt mặc định. Ưu tiên kiểm tra hai việc ngay trên dữ liệu S4: sau tiền kỳ, ý đồ đạo diễn có còn nguyên trong prompt cuối và thời lượng yêu cầu có đúng chiến lược dựng hay không.** Repo đã mô tả đủ quy trình cho drama đối thoại, từ chuyển thể, dàn cảnh, chọn take đến bàn giao. Điều còn thiếu là một lần chạy mới đi trọn quy trình, được Owner duyệt master và đạt ≤10 phút thực tế cho mỗi phút phim.

## Trạng thái dự án

- **S3** đã dựng master 4 phút 13 giây từ 65/69 shot. Còn điểm cần xem về nhận dạng, tính liên tục và phơi sáng. Owner chưa duyệt. **S4** dừng ở tiền kỳ sau 3 vòng đạo diễn, còn 13 lỗi mức S1, chưa gửi Muse và chưa có master. Tài liệu nghiệm thu ghi giới hạn 1 vòng. Cần thống nhất cách áp dụng giới hạn trước benchmark kế tiếp. [Trạng thái sản xuất](../../drama/STATUS.md) · [Tiêu chí ship](../SHIP_STOP_LINE.md)
- Audit bao phủ **127 nhánh local, 22 nhánh remote, 15 worktree**. Còn ba hướng tối ưu đang làm dở gồm dựng nhanh, QC song song và tạo take dự phòng. Audit ghi **11 phát hiện**, trong đó 4 P1 liên quan đến xóa nhầm dữ liệu dự án, công cụ benchmark có thể ghi đè tài sản, bước dàn lại cảnh ghi đè quyết định đạo diễn, và dựng lại bảng duyệt ảnh có thể biến kết quả cũ thành PASS. Cần bảo toàn WIP và tính đến hai rủi ro dữ liệu khi dùng công cụ trên tài sản thật. Bản audit và bảng việc dở lưu trên máy trong `Documents/Codex/2026-11-29/au/outputs/`.

## Bằng chứng quyết định hướng Muse

| Vấn đề | Bằng chứng và hàm ý |
|---|---|
| **Ảnh đầu và điểm nối** | Cổng hiện gửi prompt, ảnh đầu và ref theo thứ tự. R47B cho thấy chuẩn hóa cùng ảnh ngang về 1280×720 nâng độ khớp khung đầu từ 14,36 lên 35,43 dB. R48 cho thấy ảnh tại điểm cắt nối hình tốt hơn snapshot riêng trên ca thử. Với góc máy mới, giữ ảnh đầu đúng bố cục; ảnh cuối shot trước có thể làm ref phụ. Ảnh đích chỉ nên dùng để diễn tả trạng thái mong muốn. [Báo cáo R1–R51](../../muse/research/Bao-cao-tong-hop-kiem-chung-Muse-FINAL.md) |
| **Prompt** | Cả S3 và S4 dùng `default`. Biến thể `sixpart` đã có trong compiler; thử nghiệm 3C ghi D6 sai 50% số từ theo phép đo WER, nên chưa có cơ sở đổi mặc định. Tại B012, đạo diễn đặt điện thoại trong tay bạn học ở tiền cảnh, rồi bước dàn lại cảnh yêu cầu đưa nó xuống dưới khung. Đây là lỗi cụ thể có thể kiểm trước khi sinh video. [Kết quả 3C](../../drama/STATUS.md). Hồ sơ chạy cục bộ: `films/farmer25_s4/BENCH_SHIP.md`. |
| **Độ dài shot** | S3 yêu cầu 10 giây ở 69/69 shot. S4 bật ngân sách Muse I/O và chọn đoạn theo chất lượng nhưng tắt `muse_request_10s`; **48/66 prompt yêu cầu kết thúc sau 5 giây**. Đây là dữ liệu đầu vào của S4. Trong nghiên cứu riêng trên 30 take đầu, chỉ 16 có đoạn đạt, trung bình **3,95 giây dùng được/take đầu**. Kéo thời gian hành động trong prompt lên 7 giây chưa cho lợi thế so với đối chứng. Cảnh hai người không thoại đạt 6/6, trung bình 8,25 giây; toàn cảnh chỉ đạt 2/6. Hãy lập kế hoạch theo loại shot và cắt theo hành động hoặc câu thoại thực sự hoàn tất. Manifest cục bộ: `projects/farmer25_s4/shots_manifest.json`. [Nghiên cứu Muse I/O](../MUSE_IO_STUDY.md) |

**Ba repo tham khảo** đóng góp ba ý có thể dùng riêng: chỉ định vai trò từng ảnh ref từ [masonmosen](https://github.com/masonmosen/muse-video-prompt-skill), dùng cặp keyframe để duyệt trạng thái trước–sau từ [The Last Lantern](https://github.com/sonlovinbot-team/Muse-animated-short-film), và đối chiếu storyboard với prompt sau biên dịch từ [LuoJiangYong](https://github.com/LuoJiangYong/muse-video-skill). Hai nguồn sau lần lượt minh họa hoạt hình có thuyết minh và bộ biên dịch cho Seedance. Link thứ tư dẫn qua LINE LIFF và trả HTTP 403, nên nội dung chưa xác minh được.

## Ba quyết định đề nghị Claude xem xét

1. **Ưu tiên ngay, 0 lượt sinh.** Trên bản sao S4, biên dịch lại 66 shot với cùng dữ liệu và hai giá trị của `muse_request_10s`. So ba mục riêng: thời lượng yêu cầu, thời lượng dự kiến dựng và nội dung bắt buộc. Truy riêng B012 qua các bước cho tới prompt cuối. Điều kiện đạt là còn đúng người giữ điện thoại, đúng vị trí trong khung, và giải thích được mọi yêu cầu 5 giây còn lại.
2. **Nếu Owner mở đợt thử prompt, tối đa 12 lượt gửi.** Chọn 6 shot, mỗi shot có A mặc định và B chỉ thêm một câu nêu vai trò ref. Giữ nguyên ảnh, hành động, máy, thoại; đảo thứ tự A/B. Chấm mù clip chuyển động có tiếng. Chỉ chuyển sang xác nhận trên cảnh mới nếu B thắng ≥4/6 cặp về đúng người, đúng vật và số giây dùng được, đồng thời không phát sinh lỗi nghiêm trọng.
3. **Nếu cần quyết định có nên gộp beat, tối đa 9 lượt gửi.** Chọn 3 cặp beat hai người cùng cảnh và cùng trục. Mỗi cặp so hai shot riêng với một shot gộp. Chấm đủ hai hành động theo đúng thứ tự, phản ứng và điểm cắt. So số giây kể chuyện đạt trên **toàn bộ lượt gửi**, tính cả lượt hỏng và loại phần đứng chờ thừa. Chỉ áp dụng kết quả cho loại shot đã thử.

Phần tư vấn dựa trên mã, manifest và báo cáo chạy đã lưu. Hai đợt thử live là phương án để Owner cân nhắc. Lần tổng hợp này không phát sinh lượt tạo video hay đánh giá sáng tạo mới.
