#include <fstream>
#include <sstream>
#include <string>
#include <vector>

namespace {
using DefRecord = void (*)(int, const char*, double, double, double, double);

int read_def(const char* path, DefRecord emit, bool include_placed) {
    std::ifstream file(path);
    if (!file) return 1;
    enum { none, components, pins } section = none;
    double units = 0;
    bool die = false;
    std::string line, stmt;
    auto parse = [&]() {
        for (char& ch : stmt) if (ch == '(' || ch == ')') ch = ' ';
        std::istringstream words(stmt);
        std::string token, name;
        words >> token;
        if (token == "UNITS") {
            if (!(words >> token) || token != "DISTANCE" || !(words >> token) || token != "MICRONS" ||
                !(words >> units) || !(units > 0)) return false;
        } else if (token == "DIEAREA") {
            double x0, y0, x1, y1;
            if (!(units > 0) || !(words >> x0 >> y0 >> x1 >> y1) || !(x0 < x1 && y0 < y1) || words >> token) return false;
            emit(0, "", x0/units, y0/units, x1/units, y1/units);
            die = true;
        } else if (token == "COMPONENTS") {
            section = components;
        } else if (token == "PINS") {
            section = pins;
        } else if (token == "-" && section != none) {
            if (!(words >> name)) return false;
            while (words >> token) {
                if (token != "+") continue;
                if (!(words >> token)) return false;
                if (token != "FIXED" && token != "COVER" && !((section == pins || include_placed) && token == "PLACED")) continue;
                double x, y;
                if (!(units > 0) || !(words >> x >> y)) return false;
                emit(section == components ? 1 : 2, name.c_str(), x/units, y/units, 0, 0);
                break;
            }
        }
        return true;
    };
    while (std::getline(file, line)) {
        const auto comment = line.find('#');
        if (comment != std::string::npos) line.resize(comment);
        std::istringstream head(line);
        std::string first, second;
        if (head >> first >> second && first == "END") {
            section = none;
            stmt.clear();
            continue;
        }
        for (const char ch : line) {
            if (ch == ';') {
                if (!parse()) return 2;
                stmt.clear();
            } else {
                stmt.push_back(ch);
            }
        }
        stmt.push_back(' ');
    }
    return die ? 0 : 2;
}
}

extern "C" int evo_read_def(const char* path, DefRecord emit) { return read_def(path, emit, false); }
extern "C" int evo_read_def_placed(const char* path, DefRecord emit) { return read_def(path, emit, true); }
