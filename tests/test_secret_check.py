from brain_eleven.runtime.secret_check import contains_secret


def test_bold_english_label_rejected():
    assert contains_secret("**password:** Kedi1234!x")


def test_table_value_cell_rejected():
    assert contains_secret("| şifre | Kedi1234!x |")


def test_plain_prose_passes():
    assert not contains_secret("şifre filtresi düzeltildi")


def test_empty_table_passes():
    table = "| şifre | açıklama |\n|---|---|\n| parola | kullanıcıdan alınır |"
    assert not contains_secret(table)


def test_task_name_passes():
    assert not contains_secret("task-20261224-124154-sifre-filtresi")
